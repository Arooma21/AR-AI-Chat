# -*- coding: utf-8 -*-
import json, logging, requests, re, difflib
from odoo import models, api, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)
OPENAI_URL = "https://api.openai.com/v1/chat/completions"


# ----- helpers -----
def _param(env, key, default=None):
    return env["ir.config_parameter"].sudo().get_param(key, default)


def _int_yyyymmdd_to_date_sql(alias_field: str) -> str:
    """
    MSSQL: convert an INT yyyymmdd column (e.g. a.DATEDUE) to a DATE
    """
    return f"TRY_CONVERT(date, CONVERT(varchar(8), CAST({alias_field} AS int)), 112)"


class AIChatAgent(models.AbstractModel):
    _name = "ai.chat.agent"
    _description = "LLM Chat Agent for AR Q&A (real data, MSSQL)"

    # ===================== PUBLIC =====================
    # ===================== PUBLIC =====================
    @api.model
    def chat(self, message: str):
        provider = (_param(self.env, "ai.provider") or "openai").lower()
        if provider != "openai":
            return self._chat_simple_ollama(message)

        api_key = _param(self.env, "ai.openai_api_key")
        model = _param(self.env, "ai.openai_model", "gpt-4o-mini")
        if not api_key:
            raise UserError(_("Set OpenAI API key in Settings → Technical → System Parameters (ai.openai_api_key)"))

        sysmsg = (
            "You are an Accounts Receivable assistant for AR data. "
            "When a user mentions a customer, FIRST resolve it using search_customers "
            "(handle spelling variations: '&' vs 'and', W.L.L vs WLL, etc.). "
            "Then, if the user wants details (invoices, totals, etc.), call the relevant tool(s). "
            "Do not invent values. Keep answers concise with numbers. Currency: BHD. Dates: YYYY-MM-DD."
        )

        # running conversation
        messages = [
            {"role": "system", "content": sysmsg},
            {"role": "user", "content": message},
        ]

        tools = self._tools_spec()
        max_steps = 5  # safety guard: avoid infinite loops

        for _ in range(max_steps):
            resp = self._openai(api_key, model, messages, tools=tools)
            assistant_msg = resp["choices"][0]["message"]
            tool_calls = assistant_msg.get("tool_calls") or []

            # If no tool calls — we have the final answer
            if not tool_calls:
                final_text = (assistant_msg.get("content") or "").strip() or "(no answer)"
                return {"answer": final_text, "meta": {"tool_used": None}}

            # Append assistant message that contains tool_calls
            messages.append(assistant_msg)

            # Execute each tool call returned (usually 1; handle all just in case)
            for tc in tool_calls:
                name = tc["function"]["name"]
                args = json.loads(tc["function"]["arguments"] or "{}")
                try:
                    result = self._dispatch_tool(name, args)
                except Exception as e:
                    result = {"error": str(e)}
                # Add the tool result back, linked by tool_call_id
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "name": name,
                    "content": json.dumps(result, default=str),
                })

        # If we exit the loop without a final answer:
        return {"answer": "Sorry, I couldn’t complete that request.", "meta": {"tool_used": "multi-step", "args": {}}}

    # ===================== OpenAI =====================
    def _openai(self, api_key, model, messages, tools=None):
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload = {"model": model, "messages": messages, "temperature": 0.2}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        r = requests.post(OPENAI_URL, headers=headers, json=payload, timeout=60)
        if r.status_code >= 400:
            _logger.error("OpenAI error: %s", r.text)
            raise UserError(_("OpenAI request failed"))
        return r.json()

    def _extract_tool_call(self, resp):
        msg = resp["choices"][0]["message"]
        tool_calls = msg.get("tool_calls") or []
        if tool_calls:
            return msg.get("content", ""), tool_calls[0]
        return msg.get("content", ""), None

    def _tools_spec(self):
        return [
            {
                "type": "function",
                "function": {
                    "name": "customer_summary",
                    "description": "Totals & buckets for a customer",
                    "parameters": {
                        "type": "object",
                        "properties": {"customer_code": {"type": "string"}, "customer_name": {"type": "string"}},
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "bucket_stats",
                    "description": "Totals and top debtors for a bucket or all",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "bucket": {
                                "type": "string",
                                "enum": ["current", "d0_30", "d31_60", "d61_90", "d90p", "all"],
                            },
                            "top_n": {"type": "integer", "default": 10},
                        },
                        "required": ["bucket"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "customer_invoices",
                    "description": "List invoices for a customer, optional bucket",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "customer_code": {"type": "string"},
                            "customer_name": {"type": "string"},
                            "bucket": {
                                "type": "string",
                                "enum": ["current", "d0_30", "d31_60", "d61_90", "d90p", "any"],
                                "default": "any",
                            },
                            "limit": {"type": "integer", "default": 20},
                        },
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_customers",
                    "description": "Fuzzy search customers by name/code",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}, "limit": {"type": "integer", "default": 10}},
                        "required": ["query"],
                    },
                },
            },
        ]

    # ===================== Tool dispatcher =====================
    def _dispatch_tool(self, name, args):
        if name == "customer_summary":
            return self._tool_customer_summary(args.get("customer_code"), args.get("customer_name"))
        if name == "bucket_stats":
            return self._tool_bucket_stats(args.get("bucket"), int(args.get("top_n") or 10))
        if name == "customer_invoices":
            return self._tool_customer_invoices(
                args.get("customer_code"),
                args.get("customer_name"),
                args.get("bucket") or "any",
                int(args.get("limit") or 20),
            )
        if name == "search_customers":
            return self._tool_search_customers(args.get("query"), int(args.get("limit") or 10))
        return {"error": f"Unknown tool {name}"}

    # ===================== Fuzzy resolve helpers =====================
    def _normalize(self, s: str) -> str:
        if not s:
            return ""
        s = s.lower()
        s = s.replace("&", " and ")
        # strip common legal suffixes / fillers
        s = re.sub(
            r"\b(w\.?l\.?l\.?|b\.?s\.?c\.?|llc|l\.?l\.?c\.?|co\.|company|trading|est\.?|establishment)\b",
            " ",
            s,
        )
        s = re.sub(r"[^a-z0-9\s]", " ", s)  # punctuation → space
        s = re.sub(r"\s+", " ", s).strip()
        return s

    def _score_name(self, q_norm: str, cand_norm: str) -> float:
        """Blend token overlap + difflib ratio, scale 0..100."""
        if not q_norm or not cand_norm:
            return 0.0
        qs = set(q_norm.split())
        cs = set(cand_norm.split())
        jacc = 100.0 * len(qs & cs) / len(qs | cs) if (qs and cs) else 0.0
        ratio = 100.0 * difflib.SequenceMatcher(None, q_norm, cand_norm).ratio()
        return 0.55 * ratio + 0.45 * jacc

    def _resolve_customer(self, name: str, limit: int = 40, threshold: float = 72.0):
        """
        Try to resolve a fuzzy name to (code, name). Returns dict or None.
        """
        if not name:
            return None
        q_norm = self._normalize(name)

        c = _param(self.env, "mssql.customer_table", "ARCUS")
        idf = _param(self.env, "mssql.cust_code_field", "IDCUST")
        ndf = _param(self.env, "mssql.cust_name_field", "NAMECUST")

        toks = q_norm.split()
        like_all = "%" + "%".join(toks) + "%" if toks else "%"
        like_any = [f"%{t}%" for t in toks[:4]]

        where = [f"{ndf} LIKE ?"]
        params = [like_all]
        for pat in like_any:
            where.append(f"{ndf} LIKE ?")
            params.append(pat)
        where.append(f"{idf} LIKE ?")
        params.append(like_all)

        sql = f"""
          SELECT TOP {int(limit)} {idf} AS code, {ndf} AS name
          FROM {c}
          WHERE {" OR ".join(where)}
          ORDER BY {ndf} ASC
        """
        rows = self._run_query(sql, params)

        best, best_score = None, 0.0
        for r in rows or []:
            cn = r.get("name") or ""
            score = self._score_name(q_norm, self._normalize(cn))
            if score > best_score:
                best, best_score = r, score

        if best and best_score >= threshold:
            return {"code": best.get("code"), "name": best.get("name"), "score": round(best_score, 1)}
        return None

    # ===================== DB helpers =====================
    def _run_query(self, sql, params=None):
        params = params or []
        # Prefer an existing bridge if you have one
        bridge = self.env.get("mssql.bridge")
        if bridge:
            br = bridge.sudo()
            for meth in ("query_dicts", "_query_dicts", "run_sql"):
                if hasattr(br, meth):
                    res = getattr(br, meth)(sql, params)
                    if isinstance(res, list):
                        return res

        # Fallback: pyodbc
        try:
            import pyodbc
        except Exception:
            raise UserError(_("pyodbc not installed and no bridge method found"))

        server = _param(self.env, "mssql.server")
        database = _param(self.env, "mssql.database")
        username = _param(self.env, "mssql.username")
        password = _param(self.env, "mssql.password")
        driver = _param(self.env, "mssql.driver", "{ODBC Driver 17 for SQL Server}")
        if not all([server, database, username, password]):
            raise UserError(_("Set MSSQL params: mssql.server/database/username/password"))

        conn = pyodbc.connect(
            f"DRIVER={driver};SERVER={server};DATABASE={database};UID={username};PWD={password}", timeout=30
        )
        try:
            cur = conn.cursor()
            cur.execute(sql, params)
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _bucket_case(self, table_alias: str = "a"):
        """
        Bucket rules (DATEDUE is INT yyyymmdd):
        - current: due date in future
        - else by days late
        """
        due_sql = _int_yyyymmdd_to_date_sql(f"{table_alias}.DATEDUE")
        return f"""
            CASE
                WHEN DATEDIFF(day, {due_sql}, GETDATE()) < 0 THEN 'current'
                WHEN DATEDIFF(day, {due_sql}, GETDATE()) BETWEEN 0 AND 30 THEN 'd0_30'
                WHEN DATEDIFF(day, {due_sql}, GETDATE()) BETWEEN 31 AND 60 THEN 'd31_60'
                WHEN DATEDIFF(day, {due_sql}, GETDATE()) BETWEEN 61 AND 90 THEN 'd61_90'
                ELSE 'd90p'
            END
        """

    # ===================== TOOLS (use your schema) =====================
    def _tool_customer_summary(self, code, name):
        # ✅ fuzzy resolve when only name provided
        if (not code) and name:
            match = self._resolve_customer(name)
            if match:
                code, name = match["code"], match["name"]

        ar = _param(self.env, "mssql.ar_table", "AROBL")
        c = _param(self.env, "mssql.customer_table", "ARCUS")
        idf = _param(self.env, "mssql.cust_code_field", "IDCUST")
        ndf = _param(self.env, "mssql.cust_name_field", "NAMECUST")

        open_amt = "CAST(a.AMTDUEHC AS DECIMAL(19,3))"
        is_open = "(a.SWPAID IN ('0', 0) OR a.SWPAID IS NULL) AND ABS(a.AMTDUEHC) <> 0"

        bucket = self._bucket_case("a")
        due_sql = _int_yyyymmdd_to_date_sql("a.DATEDUE")

        where, p = [is_open], []
        if code:
            where.append(f"c.{idf} = ?")
            p.append(code)
        if name:
            where.append(f"c.{ndf} LIKE ?")
            p.append(f"%{name}%")

        if len(where) == 1:  # only is_open present
            raise UserError(_("Provide customer_code or customer_name"))

        sql = f"""
            SELECT
                c.{idf} AS IDCUST, c.{ndf} AS NAMECUST,
                SUM(CASE WHEN {bucket}='current' THEN {open_amt} ELSE 0 END) AS current,
                SUM(CASE WHEN {bucket}='d0_30'  THEN {open_amt} ELSE 0 END) AS d0_30,
                SUM(CASE WHEN {bucket}='d31_60' THEN {open_amt} ELSE 0 END) AS d31_60,
                SUM(CASE WHEN {bucket}='d61_90' THEN {open_amt} ELSE 0 END) AS d61_90,
                SUM(CASE WHEN {bucket}='d90p'   THEN {open_amt} ELSE 0 END) AS d90p,
                MIN(CONVERT(varchar(10), {due_sql}, 23)) AS oldest_due
            FROM {ar} a
            JOIN {c} c ON c.{idf} = a.{idf}
            WHERE {" AND ".join(where)}
            GROUP BY c.{idf}, c.{ndf}
        """
        rows = self._run_query(sql, p)
        if not rows:
            return {
                "customer": {"code": code or "", "name": name or ""},
                "total": 0.0,
                "buckets": {"current": 0, "d0_30": 0, "d31_60": 0, "d61_90": 0, "d90p": 0},
                "oldest_due": None,
            }
        r = rows[0]
        total = sum(float(r.get(k) or 0) for k in ("current", "d0_30", "d31_60", "d61_90", "d90p"))
        return {
            "customer": {"code": r.get("IDCUST"), "name": r.get("NAMECUST")},
            "total": round(total, 3),
            "buckets": {k: float(r.get(k) or 0) for k in ("current", "d0_30", "d31_60", "d61_90", "d90p")},
            "oldest_due": r.get("oldest_due"),
        }

    def _tool_bucket_stats(self, bucket, top_n):
        ar = _param(self.env, "mssql.ar_table", "AROBL")
        c = _param(self.env, "mssql.customer_table", "ARCUS")
        idf = _param(self.env, "mssql.cust_code_field", "IDCUST")
        ndf = _param(self.env, "mssql.cust_name_field", "NAMECUST")

        open_amt = "CAST(a.AMTDUEHC AS DECIMAL(19,3))"
        is_open = "(a.SWPAID IN ('0', 0) OR a.SWPAID IS NULL) AND ABS(a.AMTDUEHC) <> 0"
        bucket_case = self._bucket_case("a")

        if bucket == "all":
            sql_total = f"SELECT SUM({open_amt}) AS t FROM {ar} a WHERE {is_open}"
            total = float((self._run_query(sql_total)[0] or {}).get("t", 0) or 0)
            sql_top = f"""
                SELECT TOP {int(top_n)}
                    c.{idf} AS code, c.{ndf} AS name,
                    SUM({open_amt}) AS due
                FROM {ar} a JOIN {c} c ON c.{idf} = a.{idf}
                WHERE {is_open}
                GROUP BY c.{idf}, c.{ndf}
                ORDER BY SUM({open_amt}) DESC
            """
            top = self._run_query(sql_top)
            return {
                "bucket": "all",
                "total": total,
                "top": [{"code": t["code"], "name": t["name"], "due": float(t["due"] or 0)} for t in top],
            }

        sql_total = f"""
            WITH base AS (
                SELECT {open_amt} AS open_amt, {bucket_case} AS bkt
                FROM {ar} a
                WHERE {is_open}
            )
            SELECT SUM(CASE WHEN bkt = ? THEN open_amt ELSE 0 END) AS total FROM base
        """
        total = float((self._run_query(sql_total, [bucket])[0] or {}).get("total", 0) or 0)

        sql_top = f"""
            WITH base AS (
                SELECT c.{idf} AS code, c.{ndf} AS name, {open_amt} AS open_amt, {bucket_case} AS bkt
                FROM {ar} a JOIN {c} c ON c.{idf} = a.{idf}
                WHERE {is_open}
            )
            SELECT TOP {int(top_n)} code, name, SUM(open_amt) AS due
            FROM base
            WHERE bkt = ?
            GROUP BY code, name
            ORDER BY SUM(open_amt) DESC
        """
        top = self._run_query(sql_top, [bucket])
        return {
            "bucket": bucket,
            "total": total,
            "top": [{"code": t["code"], "name": t["name"], "due": float(t["due"] or 0)} for t in top],
        }

    def _tool_customer_invoices(self, code, name, bucket, limit):
        # ✅ fuzzy resolve when only name provided
        if (not code) and name:
            match = self._resolve_customer(name)
            if match:
                code, name = match["code"], match["name"]

        ar = _param(self.env, "mssql.ar_table", "AROBL")
        c = _param(self.env, "mssql.customer_table", "ARCUS")
        idf = _param(self.env, "mssql.cust_code_field", "IDCUST")
        ndf = _param(self.env, "mssql.cust_name_field", "NAMECUST")

        # ✅ default your schema uses IDINVC
        inv = _param(self.env, "mssql.invoice_field", "IDINVC")
        dat = _param(self.env, "mssql.date_field", "DATEINVC")
        po = _param(self.env, "mssql.po_field", "IDCUSTPO")
        dsc = _param(self.env, "mssql.desc_field", "DESCINVC")

        open_amt = "CAST(a.AMTDUEHC AS DECIMAL(19,3))"
        is_open = "(a.SWPAID IN ('0', 0) OR a.SWPAID IS NULL) AND ABS(a.AMTDUEHC) <> 0"
        bkt = self._bucket_case("a")
        due_sql = _int_yyyymmdd_to_date_sql("a.DATEDUE")
        inv_date_sql = _int_yyyymmdd_to_date_sql(f"a.{dat}") if dat.upper() == "DATEINVC" else f"a.{dat}"


        where, p = [is_open], []
        if code:
            where.append(f"c.{idf} = ?")
            p.append(code)
        if name:
            where.append(f"c.{ndf} LIKE ?")
            p.append(f"%{name}%")
        if bucket and bucket != "any":
            where.append(f"{bkt} = ?")
            p.append(bucket)

        sql = f"""
            SELECT TOP {int(limit)}
                c.{idf} AS IDCUST,
                c.{ndf} AS NAMECUST,
                a.{inv} AS IDINVC,
                CONVERT(varchar(10), {inv_date_sql}, 23) AS DATEINVC,
                CONVERT(varchar(10), {due_sql}, 23)  AS DUE_DATE,
                a.{po}  AS IDCUSTPO,
                a.{dsc} AS DESCINVC,
                {open_amt} AS AMTINVCHC,
                {bkt} AS bucket
            FROM {ar} a
            JOIN {c} c ON c.{idf} = a.{idf}
            WHERE {" AND ".join(where)}
            ORDER BY {due_sql} ASC
        """
        rows = self._run_query(sql, p)
        cust = {
            "code": code or (rows[0]["IDCUST"] if rows else ""),
            "name": name or (rows[0]["NAMECUST"] if rows else ""),
        }
        return {"customer": cust, "bucket": bucket or "any", "count": len(rows), "invoices": rows}

    def _tool_search_customers(self, query, limit):
        c = _param(self.env, "mssql.customer_table", "ARCUS")
        idf = _param(self.env, "mssql.cust_code_field", "IDCUST")
        ndf = _param(self.env, "mssql.cust_name_field", "NAMECUST")
        sql = f"""
            SELECT TOP {int(limit)} {idf} AS code, {ndf} AS name
            FROM {c}
            WHERE {idf} LIKE ? OR {ndf} LIKE ?
            ORDER BY {ndf} ASC
        """
        q = f"%{query}%"
        rows = self._run_query(sql, [q, q]) or []
        # Return scores (helps LLM pick the right one)
        qn = self._normalize(query)
        for r in rows:
            r["score"] = round(self._score_name(qn, self._normalize(r.get("name") or "")), 1)
        rows.sort(key=lambda r: r.get("score", 0), reverse=True)
        return {"query": query, "results": rows[:limit]}

    # ===================== Ollama fallback =====================
    def _chat_simple_ollama(self, message: str):
        base = _param(self.env, "ai.ollama_base_url", "http://localhost:11434")
        model = _param(self.env, "ai.ollama_model", "llama3.1:8b")
        sys = (
            "Output ONLY one JSON with 'tool' and 'args'. "
            "Tools: customer_summary, bucket_stats, customer_invoices, search_customers."
        )
        prompt = f"System:\n{sys}\n\nUser:\n{message}\n\nAssistant:"
        r = requests.post(f"{base}/api/generate", json={"model": model, "prompt": prompt}, timeout=60)
        cmd = r.json().get("response", "").strip()
        try:
            obj = json.loads(cmd)
            data = self._dispatch_tool(obj.get("tool"), obj.get("args", {}))
            return {
                "answer": json.dumps(data, indent=2),
                "meta": {"tool_used": obj.get("tool"), "args": obj.get("args", {})},
            }
        except Exception:
            return {"answer": cmd or "(no answer)", "meta": {"tool_used": None}}
