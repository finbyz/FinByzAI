# Copyright (c) 2025, Finbyz Tech Pvt Ltd and contributors
# For license information, please see license.txt

import importlib
import json
import os
import re
import frappe
from frappe.model.document import Document
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from langchain_core.tools import BaseTool,Tool, StructuredTool
import sys


# These fields decide which Python code an agent runs when it calls the tool.
CODE_FIELDS = ("tool_type", "from_package", "tool_function", "module", "is_custom")


class AITool(Document):
    def _check_who_sets_code(self):
        """Only a System Manager may point a tool at code. Install and migrate are not a user."""
        if frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch:
            return
        before = self.get_doc_before_save()
        if before and not any((before.get(f) or None) != (self.get(f) or None) for f in CODE_FIELDS):
            return
        if "System Manager" not in frappe.get_roles():
            frappe.throw(
                "Only a System Manager can add a tool or change the code it runs",
                frappe.PermissionError,
            )

    def validate(self):
        self.tool_type = self.tool_type or "Function"
        self._check_who_sets_code()
        self.execution_side = (
            "Provider" if self.tool_type == "Provider Built-in" else "Application"
        )

        if self.tool_type != "Provider Built-in":
            return

        if not self.tool_key or not re.fullmatch(r"[a-z][a-z0-9_]*", self.tool_key):
            frappe.throw(
                "Tool Key is required for provider built-in tools and must use "
                "lowercase letters, numbers, and underscores"
            )
        if self.configuration_schema:
            try:
                schema = json.loads(self.configuration_schema)
                Draft202012Validator.check_schema(schema)
            except (TypeError, json.JSONDecodeError, SchemaError) as exc:
                frappe.throw(f"Configuration Schema is invalid: {exc}")
        if not self.provider_mappings:
            frappe.throw("At least one Provider Mapping is required")

    def after_insert(self):
        if (self.tool_type or "Function") != "Function":
            return
        # Source files are written only on a developer bench, never from a live form.
        if not frappe.conf.developer_mode or self.from_package:
            return
        if not frappe.scrub(self.name).isidentifier():
            frappe.throw("Tool Name may use only letters, numbers, spaces, hyphens and underscores")

        file_path = self._get_file_path()
        self.tool_function = self.get_tool_path()

        safe_name = frappe.scrub(self.name)
        boilerplate = f'''# Auto-generated LangChain tool for: {safe_name}
# Module: {self.module}

from typing import Any
from langchain_core.tools import tool

@tool("{safe_name}", return_direct=False)
def {frappe.scrub(self.name)}_tool(input: Any) -> Any:
    """
    {(self.description or "").replace(chr(92), "/").replace('"', "'")}

    Args:
        input (Any): Input to the tool

    Returns:
        Any: Tool output
    """
    # TODO: Implement your logic here
    return input

'''

        # Only create if it doesn’t already exist
        if not os.path.exists(file_path):
            with open(file_path, "w") as f:
                f.write(boilerplate)

    def on_update(self):
        """Handle renaming (if the AI Tool name changes)"""
        if (self.tool_type or "Function") != "Function":
            return
        if not frappe.conf.developer_mode:
            return

        prev_doc = self.get_doc_before_save() or {}
        old_name = prev_doc.get('name')
        if old_name and old_name != self.name:
            old_file = self._get_file_path(old_name)
            new_file = self._get_file_path(self.name)

            if os.path.exists(old_file):
                os.rename(old_file, new_file)

    def on_trash(self):
        """Delete the tool file if AI Tool is deleted"""
        if (self.tool_type or "Function") != "Function":
            return
        if not frappe.conf.developer_mode:
            return

        file_path = self._get_file_path()
        if os.path.exists(file_path):
            os.remove(file_path)

    def _get_file_path(self, name=None):
        """Helper to get the tool file path inside the correct module"""
        if not name:
            name = self.name

        tool_path = frappe.get_module_path(self.module, 'ai_tools')

        os.makedirs(tool_path, exist_ok=True)

        file_name = f"{frappe.scrub(name)}.py"
        return os.path.join(tool_path, file_name)
    
    def get_tool_path(self):
        """Return the dotted import path to the tool function"""
        if self.from_package:
            dotted = self.tool_function or ""
            if not dotted:
                frappe.throw("For packaged tools, provide full dotted function path in Tool Function")
            return dotted

        app_name = frappe.get_value("Module Def", self.module, 'app_name')
        if not app_name:
            frappe.throw(f"App not found for module '{self.module}'")

        module_name = frappe.scrub(self.module)
        tool_name = frappe.scrub(self.name)
        base_path = f"{app_name}.{module_name}.ai_tools.{tool_name}.{tool_name}_tool"

        return base_path
    
    def get_tool(self):
        if (self.tool_type or "Function") != "Function":
            frappe.throw(
                f"{self.name} is a provider built-in tool and cannot be loaded "
                "as an application function"
            )
        tool_path = self.get_tool_path()
        safe_name = frappe.scrub(self.name)
        try:
            module_path, func_name = tool_path.rsplit('.', 1)
            if module_path in sys.modules:
                del sys.modules[module_path]
            mod = __import__(module_path, fromlist=[func_name])
            importlib.reload(mod)
            func = getattr(mod, func_name)

            if isinstance(func,BaseTool):
                return func
            try:
                return StructuredTool.from_function(
                    func=func,
                    name=safe_name,
                    description=self.description or f"Tool: {safe_name}",
                    infer_schema=True,
                )
            except Exception:
                return Tool.from_function(
                    func=func,
                    name=safe_name,
                    description=self.description or f"Tool: {safe_name}"
                )
        except Exception as e:
            frappe.log_error(f"Failed to load tool {self.name}: {e}")
