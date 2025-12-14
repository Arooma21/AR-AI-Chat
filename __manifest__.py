# -*- coding: utf-8 -*-
{
    "name": "AR AI Chat",
    "version": "18.0.1.0.4",
    "summary": "Ask receivables questions in plain English (tool-enabled LLM)",
    "license": "LGPL-3",

    # ✅ Required dependencies
    "depends": ["base", "web"],

    # ✅ Backend assets (JS, XML, SCSS)
    "assets": {
        "web.assets_backend": [
            "ar_ai_chat/static/src/xml/ai_chat_panel.xml",
            "ar_ai_chat/static/src/js/ai_chat_action.js",
            "ar_ai_chat/static/src/scss/ai_chat_panel.scss",
        ],
    },

    # ✅ Odoo views
    "data": [
        "views/menu.xml",
    ],

    # ✅ App icon (shows in Apps list & module page)
    "images": [
        "ar_ai_chat/static/description/icon.png",
    ],

    "installable": True,
    "application": True,
}
