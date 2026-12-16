"""Bring the 30 website test questions up to date: several accepted links per question,
checked against every sitemap page on 16 Dec 2026 (TASK41808)."""

import frappe

from finbyzai.hub.knowledge_setup import WEBSITE_KB, _questions


def execute():
	if not frappe.db.exists("Flow Knowledge Base", WEBSITE_KB):
		return  # set_up_knowledge has not made the base yet; it loads the current questions
	_questions()
