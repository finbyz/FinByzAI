from finbyzai.ai.agent.agent_service import AgentService
from finbyzai.ai.agent.builtin_tools import BuiltinToolCompiler
import frappe
from frappe.model.document import Document
import json
from finbyzai.permission_messages import check_doc_permission


class AIAgent(Document):
    """
    Enhanced AI Agent with capabilities:
    - Multiple agent types with specialized behaviors
    - Advanced memory management
    - Tool integration and workflow capabilities
    - Conversation context and state management
    - Structured output and response formatting
    """
    
    def __init__(self, *args, **kwargs):
        self._agent_service = None
        super().__init__(*args, **kwargs)
    
    def validate(self):
        from finbyzai.ai.generation import validate_generation

        model = self.llm
        if self.agent_type == "Gemini Cache Agent" and self.gemini_cache:
            model = frappe.db.get_value("Gemini Cache", self.gemini_cache, "llm")
        if model and self.agent_type != "Image Generation Agent":
            validate_generation(model, self.get("thinking_level"), self.max_tokens)
        selected_tools = [row.tool for row in self.tools or [] if row.tool]
        if len(selected_tools) != len(set(selected_tools)):
            frappe.throw("Each AI Tool can only be selected once")
        if self.agent_type == "Gemini Cache Agent":
            if any(map(lambda x:x.type == 'system', self.messages)):
                frappe.throw("You can not set system message for Gemini Cache Agent")
        if self.enable_memory and not self.memory_type:
            frappe.throw("Memory type is required when memory is enabled")
        if not self.max_iterations:
            self.max_iterations = 25
        elif self.max_iterations < 0:
            frappe.throw("Max Iterations must be at least 1")
        if self.get("flow_agent"):
            if not self.get("flow_run_as") or self.flow_run_as == "Administrator":
                frappe.throw(frappe._("Set Flow Run As to a named service user, not Administrator."))
        self._check_flow_run_as()
        if self.temperature is not None and not 0 <= self.temperature <= 2:
            frappe.throw("Temperature must be between 0 and 2")
        if self.max_tokens is not None and self.max_tokens < 0:
            frappe.throw("Max Tokens cannot be negative")
        if self.agent_type != "Gemini Cache Agent" and self.llm:
            llm_doc = frappe.get_doc("LLM", self.llm)
            BuiltinToolCompiler(self, llm_doc).compile()
        
    def _check_flow_run_as(self):
        """The agent's tools run with this user's rights: only a System Manager may hand out more than their own."""
        if not self.get("flow_run_as") or not self.has_value_changed("flow_run_as"):
            return
        from finbyzai.workflow_builder.flow_steps import run_as_problems

        acting = None if "System Manager" in frappe.get_roles() else frappe.session.user
        if problems := run_as_problems(self.flow_run_as, acting):
            frappe.throw(problems[0], frappe.PermissionError)

    @property
    def agent_service(self):
        if self._agent_service:
            return self._agent_service
        self._agent_service = AgentService(self)
        return self._agent_service
    
    @staticmethod
    def _format_response(response):
        """Normalize an agent response into a serializable value."""
        if response is None:
            return ""
        if isinstance(response, str):
            return response
        if hasattr(response, "model_dump"):
            try:
                return response.model_dump()
            except Exception:
                pass
        if hasattr(response, "content"):
            return response.content
        if isinstance(response, dict):
            return response.get("output", response)
        return str(response)
    
    @frappe.whitelist()
    def test_agent(self, **kwargs):
        """
        Test the AI agent with automatic memory and session management.
        
        Args:
            input (str): The test query from the dialog
            **kwargs: Additional variables from the dialog
            
        Returns:
            dict: Test result with response and metadata
        """
        # Core only checks Read for a doc method. A test run costs LLM credit and saves a conversation.
        check_doc_permission(self, "write", action=frappe._("test"))
        try:
            # Get the query from 'input' field
            query = kwargs.get('input', '').strip()
            
            if not query:
                return {
                    "success": False,
                    "error": "Query is required",
                    "query": "",
                    "variables": {},
                    "agent_type": self.agent_type
                }
            
            conversation_id = kwargs.get("conversation_id")
            additional_vars = {
                key: value
                for key, value in kwargs.items()
                if key not in {"input", "conversation_id"}
            }

            self.validate()  # the form may hold unsaved changes that a save would refuse
            frappe.logger().info(f"Testing agent with query: {query}")
            frappe.logger().info(f"Additional variables: {additional_vars}")

            response = self.agent_service.invoke(
                query=query,
                conversation_id=conversation_id,
                **additional_vars,
            )

            formatted_response = self._format_response(response)

            return {
                "success": True,
                "response": formatted_response,
                "query": query,
                "variables": additional_vars,
                "agent_type": self.agent_type,
                "llm": self.llm if self.agent_type != "Gemini Cache Agent" else self.gemini_cache,
                "memory_enabled": self.enable_memory,
                "conversation_id": self.agent_service.conversation_id,
            }
            
        except Exception as e:
            error_msg = str(e)
            frappe.log_error(
                title=f"Error in test_agent for {self.name}",
                message=f"Query: {kwargs.get('input', '')}\nError: {error_msg}\n\n{frappe.get_traceback()}"
            )
            
            return {
                "success": False,
                "error": error_msg,
                "query": kwargs.get('input', ''),
                "variables": {k: v for k, v in kwargs.items() if k != 'input'},
                "agent_type": self.agent_type,
                "llm": self.llm if self.agent_type != "Gemini Cache Agent" else self.gemini_cache
            }
