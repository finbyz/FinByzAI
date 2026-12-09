from enum import Enum
import json
import time
from typing import Any, Optional, Union
from finbyzai.ai.agent.agent_as_tool import AgentAsTool
from finbyzai.ai.agent.builtin_tools import BuiltinToolCompiler
from finbyzai.ai.agent.react_agent import ReactAgent
from finbyzai.ai.agent.structrued_agent import create_structured_agent
from finbyzai.ai.memory.base import (
    FrappeChatMessageHistory,
    FrappeConversationSummaryMemory,
)
import frappe
from frappe.model.document import Document
from langchain_litellm.chat_models import ChatLiteLLM
from langchain_core.exceptions import OutputParserException
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from json_schema_to_pydantic import create_model
from langchain_classic.agents import AgentType, initialize_agent
from langchain_classic.memory import (
    ConversationBufferMemory,
    ConversationBufferWindowMemory,
)
from langchain_core.tools import BaseTool
import warnings

import os


def configure_tracing():
    """Configure site-authorized LangSmith tracing for this worker."""
    api_key = frappe.conf.get("langsmith_api_key")
    enabled = bool(frappe.conf.get("langsmith_tracing") and api_key)
    os.environ["LANGSMITH_TRACING"] = "true" if enabled else "false"
    if enabled:
        os.environ["LANGSMITH_API_KEY"] = api_key
    else:
        os.environ.pop("LANGSMITH_API_KEY", None)
    return enabled


class AgentTypes(Enum):
    LANGCHAIN_CHAIN = "LangChain Chain"
    CONVERSATIONAL_AGENT = "Conversational Agent"
    REACT_AGENT = "ReAct Agent"
    STRUCTURED_CHAT_AGENT = "Structured Chat Agent"
    IMAGE_GENERATION_AGENT = "Image Generation Agent"
    GEMINI_CACHE_AGENT = "Gemini Cache Agent"


class AgentService:
    """
    Enhanced AI Agent with capabilities:
    - Multiple agent types with specialized behaviors
    - Advanced memory management
    - Tool integration and workflow capabilities
    - Conversation context and state management
    - Structured output and response formatting
    """

    def __init__(self, agent: Union[str, Document]) -> None:
        """
        Initialize the service with either an agent name or a loaded AIAgent doc.

        Args:
            agent (str | Document): The AI Agent name or a Frappe Document instance
        """
        self._agent_instance = None
        self._memory = None
        self._conversation_id = None
        self._is_basic_chain = False
        configure_tracing()
        try:
            # Accept both name and Document
            if isinstance(agent, str):
                self.agent_doc = frappe.get_doc("AI Agent", agent)
            else:
                self.agent_doc = agent
        except Exception as e:
            frappe.log_error(
                title="Failed to initialize AgentService",
                message=f"Agent: {agent!r}\nError: {e}"
            )
            raise

    @property
    def chat_messages(self):
        """
        Convert stored messages into LangChain message objects compatible with ChatPromptTemplate.
        Message format:
        - type: system | human | ai
        - content_type: text | image | audio | file (alias: document)
        - content: raw value (text, URL, filepath, base64)

        Media content may be templated, e.g. content "{recording_base64}" with
        content_type "audio", so the file is supplied per invoke() instead of
        being fixed on the agent record.
        
        Returns a list of tuples (role, content) suitable for ChatPromptTemplate.from_messages()
        """
        messages = []
        
        for msg in self.agent_doc.messages:
            # Map message types to LangChain roles
            role_map = {
                "system": "system",
                "human": "user",
                "ai": "assistant",
            }
            role = role_map.get(msg.type)
            if not role:
                continue
            
            content_parts = []
            
            if msg.content_type == "text":
                # Text content - preserve template variables
                content_parts.append({
                    "type": "text",
                    "text": msg.content or ""
                })
                
            elif msg.content_type == "image":
                input_value = msg.content.strip()

                if input_value.startswith("base64:"):
                    source_type, image_content = input_value.split(":", 1)
                elif input_value.startswith("file-id:"):
                    source_type, image_content = input_value.split(":", 1)
                elif input_value.startswith("image_url:"):
                    source_type, image_content = input_value.split(":", 1)
                else:
                    source_type = "image_url"
                    image_content = input_value
                
                mime_type = 'image/jpeg'
                parts = {
                    "type": "image",
                    source_type: image_content,
                }
                if source_type == "base64":
                    parts["mime_type"] = mime_type
                content_parts.append(parts)
     
            elif msg.content_type == "audio":
                input_value = (msg.content or "").strip()

                if input_value.startswith("base64:"):
                    source_type, audio_content = "base64", input_value[len("base64:"):]
                elif input_value.startswith("file-id:"):
                    source_type, audio_content = "file_id", input_value[len("file-id:"):]
                elif input_value.startswith("url:"):
                    source_type, audio_content = "url", input_value[len("url:"):]
                elif input_value.startswith(("http://", "https://")):
                    source_type, audio_content = "url", input_value
                else:
                    # Bare value, including a template variable like {recording_base64}
                    source_type, audio_content = "base64", input_value

                audio_part = {
                    "type": "audio",
                    source_type: audio_content,
                }
                if source_type == "base64":
                    audio_part["mime_type"] = (
                        getattr(msg, "mime_type", None) or "audio/mp3"
                    )
                content_parts.append(audio_part)

            elif msg.content_type in ("file", "document"):
                doc_content = msg.content
                if doc_content:
                    if doc_content.startswith(("http://", "https://")):
                        # URL-based document
                        content_parts.append({
                            "type": "document",
                            "url": doc_content
                        })
                    elif doc_content.startswith("file-"):
                        # Provider-managed file ID
                        content_parts.append({
                            "type": "document",
                            "file_id": doc_content
                        })
                    else:
                        # Assume it's a file path or base64
                        mime_type = getattr(msg, 'mime_type', None) or 'application/pdf'
                        content_parts.append({
                            "type": "document",
                            "base64": doc_content,
                            "mime_type": mime_type
                        })
            
            # Format content based on parts
            if not content_parts:
                content = ""
            elif len(content_parts) == 1 and content_parts[0]["type"] == "text":
                # Single text message - use string format for template compatibility
                content = content_parts[0]["text"]
            else:
                # Multi-part message
                content = content_parts
            
            messages.append((role, content))
        
        # Handle output schema if present
        if self.agent_doc.output_schema:
            system_idx = next(
                (i for i, (role, _) in enumerate(messages) if role == "system"),
                None
            )
            
            if system_idx is not None:
                # Append to existing system message
                role, old_content = messages[system_idx]
                if isinstance(old_content, str):
                    messages[system_idx] = (role, old_content + "\n\n{format_instructions}")
                else:
                    # Multi-part content
                    text_part = next((p for p in old_content if p["type"] == "text"), None)
                    if text_part:
                        text_part["text"] += "\n\n{format_instructions}"
                    else:
                        old_content.insert(0, {
                            "type": "text",
                            "text": "{format_instructions}"
                        })
            else:
                # Insert new system message at the beginning
                role = (
                    "system"
                    if self.agent_doc.agent_type != "Gemini Cache Agent"
                    else "user"
                )
                messages.insert(0, (role, "{format_instructions}"))
        
        return messages

    def get_output_parser(self):
        if self.agent_doc.output_schema:
            dynamic_model = create_model(
                schema=json.loads(self.agent_doc.output_schema)
            )
            output_parser = PydanticOutputParser(pydantic_object=dynamic_model)
            return output_parser
        return None

    # Sent once when a structured reply could not be parsed (see _invoke_with_json_retry).
    # No braces: the text goes through ChatPromptTemplate.
    JSON_RETRY_REMINDER = (
        "Your previous reply was not valid JSON. Reply again with only the JSON object "
        "described in the format instructions: no other text, no explanation, no code fences."
    )

    EMPTY_REPLY_RETRY_DELAY_SECONDS = 10
    STRUCTURED_REPLY_RETRIES = 2

    @staticmethod
    def _parse_problem(exc):
        """Short, prompt-safe description of why a structured reply was rejected."""
        text = str(exc).split("For troubleshooting", 1)[0]
        if "Got:" in text:
            # "Failed to parse X from completion {...}. Got: <validation errors>"
            text = text.split("Got:", 1)[1]
        text = " ".join(text.split())[:500]
        return text.replace("{", "{{").replace("}", "}}")

    def _invoke_with_json_retry(self, chain, messages, llm, output_parser, format_instructions, input_vars, invoke_kwargs):
        """Invoke the chain; if a structured (JSON) reply can't be used, ask again (up to twice).

        Models occasionally answer in prose, return an empty reply, or break a schema rule
        (a missing field, a string over its maximum length). The retry tells the model what
        was wrong, so a single bad reply no longer fails the whole run.
        """
        try:
            return chain.invoke(input_vars, **invoke_kwargs)
        except OutputParserException as exc:
            if not format_instructions:
                raise
            last_error = exc

        for attempt in range(self.STRUCTURED_REPLY_RETRIES):
            reminder = self.JSON_RETRY_REMINDER
            if not (getattr(last_error, "llm_output", None) or "").strip():
                # an empty reply is the provider dropping the request; an instant retry
                # usually gets another empty one
                time.sleep(self.EMPTY_REPLY_RETRY_DELAY_SECONDS * (attempt + 1))
            else:
                problem = self._parse_problem(last_error)
                if problem:
                    reminder = (
                        "Your previous reply could not be used: " + problem + ". Reply again with "
                        "only the JSON object described in the format instructions, following every "
                        "rule in the schema (required fields, maximum lengths): no other text, no code fences."
                    )
            frappe.logger().warning(
                f"[AI] {self.agent_doc.name}: structured reply rejected, retry {attempt + 1}"
            )
            retry_prompt = ChatPromptTemplate.from_messages([*messages, ("human", reminder)])
            try:
                return (retry_prompt | llm | output_parser).invoke(input_vars, **invoke_kwargs)
            except OutputParserException as exc:
                last_error = exc

        raise last_error

    def _get_output_parser_and_instructions(self):
        """Return (output_parser, format_instructions) tuple for structured output."""
        output_parser = self.get_output_parser()
        if output_parser:
            return output_parser, output_parser.get_format_instructions()
        return StrOutputParser(), ""
    
    @property
    def conversation_id(self):
        """Return the active persistent conversation identifier."""
        return self._conversation_id

    def get_memory(self, conversation_id=None):
        """Initialize durable memory scoped to the current user and agent."""
        if not self.agent_doc.enable_memory:
            return None

        requested_conversation = conversation_id or self._conversation_id
        if self._memory:
            if (
                requested_conversation
                and requested_conversation != self._conversation_id
            ):
                frappe.throw(
                    "This agent service is already bound to another conversation",
                    frappe.PermissionError,
                )
            return self._memory

        if self.agent_doc.memory_type == "Vector Memory":
            frappe.throw(
                "Vector Memory is disabled because the configured vector store is "
                "shared and cannot guarantee user-specific isolation"
            )

        chat_history = FrappeChatMessageHistory(
            agent_name=self.agent_doc.name,
            conversation_name=requested_conversation,
        )
        self._conversation_id = chat_history.conversation_name

        if self.agent_doc.memory_type == "Buffer Memory":
            memory = ConversationBufferMemory(
                chat_memory=chat_history,
                memory_key="chat_history",
                return_messages=True,
            )
        elif self.agent_doc.memory_type == "Window Memory":
            memory = ConversationBufferWindowMemory(
                chat_memory=chat_history,
                k=getattr(self.agent_doc, "window_size", None) or 5,
                memory_key="chat_history",
                return_messages=True,
            )
        elif self.agent_doc.memory_type == "Summary Memory":
            memory = FrappeConversationSummaryMemory(
                chat_memory=chat_history,
                llm=self.get_llm(),
                memory_key="chat_history",
                return_messages=True,
                conversation_name=self._conversation_id,
            )
        else:
            frappe.throw(f"Unsupported memory type: {self.agent_doc.memory_type}")

        self._memory = memory
        return memory

    def get_tools(self):
        """
        Return a list of LangChain Tool objects for all tools linked to this agent.
        Enhanced with tool management and workflow capabilities.
        """
        tools_list = []

        if self.agent_doc.tools:
            for ai_agent_tool in self.agent_doc.tools:
                if not getattr(ai_agent_tool, "enabled", 1):
                    continue
                tool_doc = frappe.get_doc("AI Tool", ai_agent_tool.tool)
                if not getattr(tool_doc, "enabled", 1):
                    continue
                if (getattr(tool_doc, "tool_type", None) or "Function") != "Function":
                    continue
                tool = tool_doc.get_tool()
                if tool:
                    tools_list.append(tool)
        if self.agent_doc.knowledge_base:
            kb = frappe.get_doc("Knowledge Base", self.agent_doc.knowledge_base)
            vs = kb.get_vector_store()
            vs_tool = vs.as_tool()
            if vs_tool:
                tools_list.append(vs_tool)

        return tools_list

    @property
    def agent(self):
        """
        Initialize and return an agent using the tools linked to this agent.
        Enhanced with agent types and memory support.
        """
        if self._agent_instance is not None:
            return self._agent_instance
        tools = self.get_tools()
        model = self.get_llm()

        if self.agent_doc.agent_type == AgentTypes.REACT_AGENT.value:
            memory = self.get_memory()
            agent = ReactAgent(
                llm=model,
                tools=tools,
                prompt=ChatPromptTemplate.from_messages(self.chat_messages),
                name=self.agent_doc.name,
                output_schema=self.agent_doc.output_schema,
                max_iterations=self.agent_doc.max_iterations or 25,
            )
            self._agent_instance = agent
            return agent
        elif self.agent_doc.agent_type == AgentTypes.CONVERSATIONAL_AGENT.value:
            memory = self.get_memory()
            return self._create_conversational_agent(tools, model, memory)
        elif self.agent_doc.agent_type == AgentTypes.STRUCTURED_CHAT_AGENT.value:
            return create_structured_agent(
                llm=model,
                tools=tools,
                prompt=ChatPromptTemplate.from_messages(self.chat_messages),
                max_iterations=self.agent_doc.max_iterations or 25,
                verbose=bool(self.agent_doc.verbose_mode),
            )
        else:
            return self._create_basic_chain(model)

    def _create_conversational_agent(self, tools, model, memory):
        """Create a conversational agent with enhanced memory"""
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            agent = initialize_agent(
                tools=tools,
                llm=model,
                agent=AgentType.CONVERSATIONAL_REACT_DESCRIPTION,
                memory=memory,
                verbose=self.agent_doc.verbose_mode,
                max_iterations=self.agent_doc.max_iterations or 25,
            )
        self._agent_instance = agent
        return agent

    def _create_basic_chain(self, model):
        """Create a simple LangChain chain as a safe fallback when agent type is not defined."""
        messages = self.chat_messages
        # Ensure the chain consumes the dynamic query input
        messages.append(("human", "{query}"))
        prompt = ChatPromptTemplate.from_messages([*messages])

        output_parser, _ = self._get_output_parser_and_instructions()

        chain = prompt | model | output_parser
        self._agent_instance = chain
        self._is_basic_chain = True
        return chain

    def get_llm(self) -> ChatLiteLLM:
        """Get the LLM instance for this agent."""
        try:
            if self.agent_doc.agent_type == AgentTypes.GEMINI_CACHE_AGENT.value:
                cache_doc = frappe.get_doc("Gemini Cache", self.agent_doc.gemini_cache)
                llm = cache_doc._llm
            else:
                llm_doc = frappe.get_doc("LLM", self.agent_doc.llm)
                llm = llm_doc.llm
                function_tools_present = bool(self.agent_doc.knowledge_base)
                if not function_tools_present:
                    for selected_tool in self.agent_doc.tools or []:
                        if not getattr(selected_tool, "enabled", 1):
                            continue
                        tool_type = frappe.db.get_value(
                            "AI Tool", selected_tool.tool, "tool_type"
                        ) or "Function"
                        if tool_type == "Function":
                            function_tools_present = True
                            break

                compiled = BuiltinToolCompiler(
                    self.agent_doc,
                    llm_doc,
                    has_function_tools=function_tools_present,
                ).compile()
                built_in_kwargs = compiled.as_model_kwargs()
                if built_in_kwargs:
                    llm = llm.model_copy(
                        update={
                            "model_kwargs": {
                                **(llm.model_kwargs or {}),
                                **built_in_kwargs,
                            }
                        },
                    )
            model_updates = {
                "temperature": self.agent_doc.temperature,
                "thinking_level": getattr(self.agent_doc, "thinking_level", None) or "Default",
            }
            if self.agent_doc.max_tokens:
                model_updates["max_tokens"] = self.agent_doc.max_tokens
            if hasattr(llm, "model_copy"):
                llm = llm.model_copy(update=model_updates)
            return llm
        except Exception as e:
            frappe.log_error(f"Failed to get LLM for agent {self.agent_doc.name}", e)
            raise

    def get_vector_retriever(self):
        """Get vector retriever for vector memory."""
        try:
            if (
                hasattr(self.agent_doc, "knowledge_base")
                and self.agent_doc.knowledge_base
            ):
                kb = frappe.get_doc("Knowledge Base", self.agent_doc.knowledge_base)
                return kb.get_vector_store().as_retriever()
            else:
                frappe.throw("Knowledge base is required for vector memory")
        except Exception as e:
            frappe.log_error(f"Failed to get vector retriever", e)
            raise

    def invoke(self, query=None, **kwargs):
        """
        Invoke the AI agent with automatic memory and session management.

        Args:
            query (str): The user query
            kwargs (dict, optional): Additional context and parameters
        """
        if self.agent_doc.get("disabled"):
            frappe.throw(
                frappe._("AI Agent {0} is disabled. Enable it, or use the AI Function or Flow Agent that replaces it.").format(self.agent_doc.name),
                frappe.ValidationError,
            )
        if self.agent_doc.get("ai_function"):
            _deprecated(self.agent_doc.name, f"AI Function {self.agent_doc.ai_function}")
            return self._invoke_ai_function(query, **kwargs)
        if self.agent_doc.get("flow_agent"):
            _deprecated(self.agent_doc.name, f"Flow Agent {self.agent_doc.flow_agent}")
            return self._invoke_flow_agent(query, **kwargs)
        try:
            conversation_id = kwargs.pop("conversation_id", None)
            callbacks = kwargs.pop("callbacks", None)
            config = {"callbacks": callbacks} if callbacks else None
            if self.agent_doc.enable_memory:
                self.get_memory(conversation_id=conversation_id)

            if self.agent_doc.agent_type == AgentTypes.IMAGE_GENERATION_AGENT.value:
                return self._invoke_image_generation(query, **kwargs)
            elif self.agent_doc.agent_type in [
                AgentTypes.REACT_AGENT.value,
                AgentTypes.CONVERSATIONAL_AGENT.value,
                AgentTypes.STRUCTURED_CHAT_AGENT.value,
            ]:
                return self._invoke_with_agent_executor(query, config=config, **kwargs)
            else:
                if getattr(self, "_is_basic_chain", False):
                    return self._invoke_basic_chain(query, config=config, **kwargs)
                return self._invoke_langgraph_agent(query, config=config, **kwargs)
        except Exception as e:
            frappe.log_error(
                title=f"Error invoking agent {self.agent_doc.name}", message=e
            )
            raise e

    def _invoke_ai_function(self, query=None, **kwargs):
        """One-shot agents moved to hub AI Functions (TASK41807). Callers keep reading the
        result as before, such as `result.faqs[0].question`."""
        from finbyzai.hub.functions import as_attributes, run_function

        for key in ("conversation_id", "callbacks"):
            kwargs.pop(key, None)
        if query is not None:
            kwargs.setdefault("query", query)
        result = run_function(self.agent_doc.ai_function, kwargs)
        return as_attributes(result["output"])

    def _invoke_flow_agent(self, query=None, **kwargs):
        """Agents moved to Flow (TASK41809). The inputs become one message; the caller gets
        the run's text output, as the old chain agents returned. Flow logs the usage."""
        from finbyzai.hub import flow_bridge

        for key in ("conversation_id", "callbacks"):
            kwargs.pop(key, None)
        reference_doctype = kwargs.pop("reference_doctype", None)
        reference_name = kwargs.pop("reference_name", None)
        return flow_bridge.run_agent_and_wait(
            self.agent_doc.flow_agent,
            _flow_input(query, kwargs),
            run_as=self.agent_doc.get("flow_run_as"),
            reference_doctype=reference_doctype,
            reference_name=reference_name,
        )

    def _invoke_image_generation(self, query, **kwargs):
        """Handle image generation agent"""
        llm = self.get_llm()
        messages = self.chat_messages
        if query:
            messages.append(("human", "{query}"))

        prompt = ChatPromptTemplate.from_messages(
            [
                *messages,
            ]
        )

        input_vars = {"query": query, **kwargs}
        image_generation_prompt = prompt.invoke(input_vars)
        return llm.invoke(image_generation_prompt)

    def _invoke_with_agent_executor(self, query, config=None, **kwargs):
        """Invoke agent using AgentExecutor with automatic memory management"""
        try:
            agent = self.agent
            memory = self.get_memory()

            # Prepare input data
            input_data = {"input": query, "format_instructions": ""}
            output_parser, format_instructions = self._get_output_parser_and_instructions()
            input_data["format_instructions"] = format_instructions
            
            if memory:
                memory_vars = memory.load_memory_variables(input_data)
                input_data.update(memory_vars)
            input_data.update(kwargs)

            invoke_kwargs = {"config": config} if config else {}
            response = agent.invoke(input_data, **invoke_kwargs)
            # Auto-save to memory
            if (
                memory
                and self.agent_doc.agent_type
                != AgentTypes.CONVERSATIONAL_AGENT.value
                and query
                and response
            ):
                memory.save_context(
                    {"input": query},
                    {
                        "output": (
                            response.get("output", response)
                            if isinstance(response, dict)
                            else response
                        )
                    },
                )

            return response

        except Exception as e:
            frappe.log_error(f"Error in _invoke_with_agent_executor", e)
            raise

    def _invoke_langgraph_agent(self, query, config=None, **kwargs):
        """Invoke LangGraph-based agent with automatic memory management"""
        try:
            llm = self.get_llm()
            memory = self.get_memory()

            # Load memory context
            memory_context = []
            if memory:
                memory_vars = memory.load_memory_variables({"input": query})
                memory_context = memory_vars.get("chat_history", [])

            messages = self.chat_messages

            # Add memory context to messages
            if memory_context:
                for msg in memory_context:
                    if hasattr(msg, "content"):
                        if (
                            hasattr(msg, "__class__")
                            and "Human" in msg.__class__.__name__
                        ):
                            messages.append(("human", msg.content))
                        elif (
                            hasattr(msg, "__class__") and "AI" in msg.__class__.__name__
                        ):
                            messages.append(("assistant", msg.content))
                        elif (
                            hasattr(msg, "__class__")
                            and "System" in msg.__class__.__name__
                        ):
                            messages.append(("system", msg.content))

            if query:
                messages.append(("human", "{query}"))

            prompt = ChatPromptTemplate.from_messages([*messages])

            output_parser, format_instructions = self._get_output_parser_and_instructions()

            chain = prompt | llm | output_parser

            input_vars = {
                "format_instructions": format_instructions,
                "query": query,
                **kwargs,
            }
            invoke_kwargs = {"config": config} if config else {}
            response = self._invoke_with_json_retry(
                chain, messages, llm, output_parser, format_instructions, input_vars, invoke_kwargs
            )

            # Auto-save to memory
            if memory and query and response:
                memory.save_context({"input": query}, {"output": response})

            return response

        except Exception as e:
            frappe.log_error(f"Error in _invoke_langgraph_agent", e)
            raise

    def _invoke_basic_chain(self, query, config=None, **kwargs):
        """Invoke the basic chain and include configured conversation memory."""
        try:
            memory = self.get_memory()
            messages = self.chat_messages

            if memory:
                memory_vars = memory.load_memory_variables({"input": query})
                for message in memory_vars.get("chat_history", []):
                    role = {"human": "human", "ai": "assistant"}.get(
                        getattr(message, "type", "")
                    )
                    if role:
                        messages.append((role, message.content))

            messages.append(("human", "{query}"))
            prompt = ChatPromptTemplate.from_messages(messages)

            output_parser, format_instructions = self._get_output_parser_and_instructions()
            llm = self.get_llm()
            chain = prompt | llm | output_parser

            input_vars = {
                "format_instructions": format_instructions,
                "query": query,
                **kwargs,
            }

            invoke_kwargs = {"config": config} if config else {}
            response = self._invoke_with_json_retry(
                chain, messages, llm, output_parser, format_instructions, input_vars, invoke_kwargs
            )

            # Auto-save to memory
            if memory and query and response:
                memory.save_context({"input": query}, {"output": response})

            return response
        except Exception as e:
            frappe.log_error(f"Error in _invoke_basic_chain", e)
            raise


    def as_tool(self, name: Optional[str] = None, description: Optional[str] = None) -> BaseTool:
        """
        Convert this agent instance into a tool that can be used by other agents.
        
        Args:
            name: Custom name for the tool
            description: Custom description for the tool
            
        Returns:
            BaseTool: A tool that wraps this agent
        """
        
        tool_name = name or f"{self.agent_doc.name}_tool"
        
        return AgentAsTool(
            agent_service=self,
            name=tool_name,
            description=description or f"Tool that executes the {self.agent_doc.name} agent"
        )


def _deprecated(agent, target):
    import warnings

    message = f"AgentService('{agent}') is deprecated; it now runs {target}. Call it directly."
    warnings.warn(message, DeprecationWarning, stacklevel=3)
    frappe.logger("finbyzai.hub").info(message)


def _flow_input(query, inputs):
    """The old prompt templates took named inputs; a Flow agent takes one message."""
    parts = [str(query)] if query else []
    for key, value in inputs.items():
        if value not in (None, ""):
            parts.append(f"{key.replace('_', ' ').title()}:\n{value}")
    return "\n\n".join(parts)
