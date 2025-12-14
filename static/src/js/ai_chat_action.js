/** @odoo-module **/
import { registry } from "@web/core/registry";
import { Component, useState, onMounted, onWillStart } from "@odoo/owl";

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

export class AIChatPanel extends Component {
  static template = "ar_ai_chat.Panel";
  static props = { action: Object }; // so we can read context (optional)

  setup() {
    this.state = useState({ sending: false, input: "", history: [] });
    this._nextId = 0;

    // autoscroll after mount
    onMounted(() => this._scrollBottom(true));

    // optional: accept default prompt via action context
    onWillStart(async () => {
      const ctx = (this.props.action && this.props.action.context) || {};
      if (ctx.default_prompt) {
        this.state.input = ctx.default_prompt;
        if (ctx.auto_send) await this.send();
      }
    });
  }

  _scrollBottom(immediate = false) {
    const scroller = this.el?.querySelector?.(".ar-chat__body");
    if (!scroller) return;
    if (immediate) scroller.scrollTop = scroller.scrollHeight;
    else setTimeout(() => (scroller.scrollTop = scroller.scrollHeight), 0);
  }

  onKeyDown(ev) {
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      this.send();
    }
  }

  async send() {
    const msg = (this.state.input || "").trim();
    if (!msg || this.state.sending) return;

    // push user message
    this.state.history.push({ id: this._nextId++, role: "user", text: msg });
    this.state.input = "";
    this.state.sending = true;
    this._scrollBottom();

    try {
      const res = await jsonRpc("/ai/chat", { message: msg });
      const text = (res && (res.answer || res.error || JSON.stringify(res))) || "(no answer)";
      const meta = res?.meta?.tool_used ? `via ${res.meta.tool_used}` : "";
      this.state.history.push({ id: this._nextId++, role: "assistant", text, meta });
    } catch (e) {
      this.state.history.push({
        id: this._nextId++,
        role: "assistant",
        text: `⚠️ ${e.message || "Request failed"}`,
      });
    } finally {
      this.state.sending = false;
      this._scrollBottom();
    }
  }

  // optional quick-chip helper if you added chips in XML


  async copy(text) {
    try { await navigator.clipboard.writeText(text); } catch {}
  }
}

// Register the client action
registry.category("actions").add("ar_ai_chat.client", AIChatPanel);
