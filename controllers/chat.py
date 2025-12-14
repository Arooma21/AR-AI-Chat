# -*- coding: utf-8 -*-
from odoo import http
from odoo.http import request

class AIChatController(http.Controller):

    @http.route("/ai/ping", type="http", auth="user")
    def ai_ping(self):
        return request.make_response("pong", headers=[("Content-Type","text/plain")])

    @http.route("/ai/health", type="json", auth="user", methods=["POST"])
    def ai_health(self):
        env = request.env
        provider = env["ir.config_parameter"].sudo().get_param("ai.provider")
        have_model = bool(env.get("ai.chat.agent"))
        have_key = bool(env["ir.config_parameter"].sudo().get_param("ai.openai_api_key"))
        return {"ok": True, "provider": provider, "have_model": have_model, "have_openai_key": have_key}

    @http.route("/ai/chat", type="json", auth="user", methods=["POST"])
    def ai_chat(self, message=None):
        if not message:
            return {"answer": "Ask: Top 5 in d31_60, or Total due for Baker?"}
        res = request.env["ai.chat.agent"].sudo().chat(message)
        return res
