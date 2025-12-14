/** @odoo-module **/
import { registry } from "@web/core/registry";
import { Component, useState } from "@odoo/owl";

async function jsonRpc(route, params = {}) {
  const payload = { jsonrpc: "2.0", method: "call", params, id: Date.now() };
  const res = await fetch(route, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    credentials: "same-origin",
  });
  const json = await res.json();
  if (json.error) throw new Error(json.error?.data?.message || json.error?.message || "JSON-RPC error");
  return json.result;
}

class AIChatPanel extends Component {
  static template = "ar_ai_chat.AIChatPanel";
  static props = {};
  setup() {
    this.state = useState({ open:false, sending:false, input:"", history:[] });
    this._nextId = 0;
  }
  toggle() { this.state.open = !this.state.open; }
  async send() {
    const msg = (this.state.input || "").trim();
    if (!msg || this.state.sending) return;
    this.state.sending = true;
    this.state.history.push({ id: this._nextId++, role: "user", text: msg });
    this.state.input = "";
    try {
      const res = await jsonRpc("/ai/chat", { message: msg });
      const text = (res && (res.answer || res.error || JSON.stringify(res))) || "(no answer)";
      this.state.history.push({ id: this._nextId++, role: "assistant", text });
    } catch (e) {
      this.state.history.push({ id: this._nextId++, role: "assistant", text: `⚠️ ${e.message || "Request failed"}` });
    } finally {
      this.state.sending = false;
    }
  }
}
// JS-only registration; DO NOT use <systrayItem/> in XML anywhere
if (!registry.category("systray").get("ar_ai_chat.panel")) {
  registry.category("systray").add("ar_ai_chat.panel", { Component: AIChatPanel, sequence: 42 });
}
