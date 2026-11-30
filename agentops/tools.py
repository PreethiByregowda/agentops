"""Tool registry + guardrails.

Every tool an agent can call is declared here with a permission level. The platform,
not the model, decides what runs:

  read      - side-effect free (schema, SELECTs via the read-only role)
  terminal  - the agent's final structured output; validated by the platform,
              and a failed validation is returned to the agent so it can self-correct
Write actions (syncing audiences to destinations) are deliberately NOT exposed as
tools. They only happen in the activation stage, after human approval.
"""
import json
import re
import time
from dataclasses import dataclass, field
from typing import Callable

import psycopg

from . import config, db

PII_COLUMNS = {"email", "phone"}
PREVIEW_ROWS = 20


class GuardrailViolation(Exception):
    def __init__(self, policy: str, message: str):
        super().__init__(message)
        self.policy = policy


class ToolInputError(Exception):
    """Bad input from the model - returned to it as an is_error tool_result."""


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    fn: Callable[..., object]
    permission: str = "read"  # read | terminal

    def spec(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
            "strict": True,
        }


def obj(properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required if required is not None else list(properties),
        "additionalProperties": False,
    }


# ---------------------------------------------------------------------------
# SQL guardrails (defense in depth: static policy here + read-only DB role)
# ---------------------------------------------------------------------------
# The static policy is a fast, explainable first line. It is NOT the security boundary:
# the agent_readonly role + read-only, always-rolled-back transactions are (see agent_query).
_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|merge|drop|alter|create|truncate|grant|revoke|copy|call|do|execute|"
    r"prepare|deallocate|listen|notify|vacuum|analyze|cluster|reindex|refresh|comment|security|"
    r"set|reset|lock|begin|commit|rollback|savepoint|release|discard|load|import|into)\b"
)
# Functions that read server state, change session state, or execute SQL given as a string.
_FORBIDDEN_FUNCTIONS = re.compile(
    r"\b(pg_\w+|lo_\w+|dblink\w*|set_config|current_setting|\w+_to_xml\w*|query_to_\w+|"
    r"xmlparse|txid_\w+|has_\w+_privilege|inet_server_\w+|version)\s*\("
)
_RESTRICTED_SCHEMAS = re.compile(r"\b(platform|pg_catalog|pg_toast|information_schema|public)\.")
_CATALOG_RELATION = re.compile(r"\bpg_\w+|\binformation_schema\b")
_DOLLAR_TAG = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$")


@dataclass
class _Lexed:
    executable: str   # original SQL with comments blanked (literals and identifiers intact)
    normalized: str   # lowercased; literals -> '', identifiers unquoted, comments removed, "a . b" -> "a.b"


def _lex(sql: str) -> _Lexed:
    """Minimal Postgres lexer: just enough to see past comments, literals and quoting.

    Anything it cannot tokenize unambiguously (unterminated literal or comment, Unicode
    escape identifiers) is rejected rather than guessed at.
    """
    exe, norm = [], []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j
            exe.append(" "); norm.append(" ")
            continue
        if sql.startswith("/*", i):  # Postgres block comments nest
            depth, j = 1, i + 2
            while j < n and depth:
                if sql.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif sql.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            if depth:
                raise GuardrailViolation("sql.parse", "Unterminated block comment.")
            i = j
            exe.append(" "); norm.append(" ")
            continue
        if c in "uU" and sql.startswith("&", i + 1):
            raise GuardrailViolation("sql.parse", "Unicode-escaped identifiers/strings (U&) are not allowed.")
        prev_is_word = i > 0 and (sql[i - 1].isalnum() or sql[i - 1] == "_")
        if c in "eE" and i + 1 < n and sql[i + 1] == "'" and not prev_is_word:  # E'...' with backslash escapes
            j = i + 2
            while j < n:
                if sql[j] == "\\":
                    j += 2
                    continue
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                raise GuardrailViolation("sql.parse", "Unterminated string literal.")
            exe.append(sql[i:j + 1]); norm.append("''")
            i = j + 1
            continue
        if c == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                raise GuardrailViolation("sql.parse", "Unterminated string literal.")
            exe.append(sql[i:j + 1]); norm.append("''")
            i = j + 1
            continue
        if c == '"':
            j = i + 1
            while j < n:
                if sql[j] == '"':
                    if j + 1 < n and sql[j + 1] == '"':
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                raise GuardrailViolation("sql.parse", "Unterminated quoted identifier.")
            exe.append(sql[i:j + 1]); norm.append(" " + sql[i + 1:j].replace('""', '"') + " ")
            i = j + 1
            continue
        if c == "$" and not prev_is_word:
            m = _DOLLAR_TAG.match(sql, i)
            if m:
                end = sql.find(m.group(0), m.end())
                if end < 0:
                    raise GuardrailViolation("sql.parse", "Unterminated dollar-quoted string.")
                exe.append(sql[i:end + len(m.group(0))]); norm.append("''")
                i = end + len(m.group(0))
                continue
        exe.append(c); norm.append(c)
        i += 1
    normalized = re.sub(r"\s*\.\s*", ".", "".join(norm)).lower()
    return _Lexed(executable="".join(exe), normalized=normalized)


def check_sql(sql: str) -> str:
    """Static policy. Returns the SQL to execute (comments removed, trailing ';' dropped)."""
    lexed = _lex(sql or "")
    norm = lexed.normalized.strip()
    exe = lexed.executable.strip()
    while norm.endswith(";"):
        norm = norm[:-1].rstrip()
        exe = exe.rstrip()[:-1].rstrip() if exe.rstrip().endswith(";") else exe
    if ";" in norm:
        raise GuardrailViolation("sql.single_statement", "Only a single statement is allowed.")
    if not re.match(r"^\(*\s*(select|with)\b", norm):
        raise GuardrailViolation("sql.read_only", "Only SELECT / WITH queries are allowed.")
    if _FORBIDDEN.search(norm):
        raise GuardrailViolation("sql.read_only", "Query contains a forbidden keyword.")
    if _FORBIDDEN_FUNCTIONS.search(norm):
        raise GuardrailViolation("sql.function", "Query calls a function that is not allowed.")
    if _RESTRICTED_SCHEMAS.search(norm) or _CATALOG_RELATION.search(norm):
        raise GuardrailViolation("sql.scope", "Agents may only query the `warehouse` schema.")
    return exe


def mask_pii(rows: list[dict]) -> list[dict]:
    """Data minimization: the model never sees raw contact details."""
    masked = []
    for row in rows:
        masked.append({k: ("<redacted>" if k in PII_COLUMNS and v is not None else v) for k, v in row.items()})
    return masked


def agent_query(sql: str) -> list[dict]:
    """Execute model-influenced SQL. This is the security boundary, independent of check_sql:

    - runs as `agent_readonly` (SELECT on warehouse only; no platform access)
    - inside a READ ONLY transaction that is ALWAYS rolled back, so session-level changes
      (e.g. set_config('statement_timeout', '0', false)) cannot outlive the query
    - with a per-transaction statement timeout
    - as a single prepared statement: the protocol rejects multi-statement strings
    """
    conn = db.agent()
    try:
        with conn.transaction(force_rollback=True):
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(f"SET LOCAL statement_timeout = {int(config.AGENT_STATEMENT_TIMEOUT_MS)}")
                cur.execute(sql, prepare=True)
                return cur.fetchall()
    except Exception:
        # Some statements (e.g. COPY ... TO STDOUT) fail client-side but leave the session in a
        # non-idle protocol state; discard it so one bad query can't poison the worker.
        if conn.broken or conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            conn.close()
        raise


# ---------------------------------------------------------------------------
# Warehouse tools
# ---------------------------------------------------------------------------
def describe_schema() -> dict:
    rows = db.q(
        """SELECT c.table_name, c.column_name, c.data_type,
                  obj_description(('warehouse.' || quote_ident(c.table_name))::regclass) AS table_comment
           FROM information_schema.columns c
           WHERE c.table_schema = 'warehouse'
           ORDER BY c.table_name, c.ordinal_position"""
    )
    tables: dict = {}
    for r in rows:
        t = tables.setdefault(r["table_name"], {"description": r["table_comment"], "columns": {}})
        t["columns"][r["column_name"]] = r["data_type"]
    counts = {t: db.q1(f"SELECT count(*) AS n FROM warehouse.{t}")["n"] for t in tables}
    for t, n in counts.items():
        tables[t]["row_count"] = n
    return {"schema": "warehouse", "today": str(db.q1("SELECT current_date AS d")["d"]), "tables": tables}


def run_sql(sql: str) -> dict:
    s = check_sql(sql)
    total = agent_query(f"SELECT count(*) AS n FROM ({s}) AS q")[0]["n"]
    preview = agent_query(f"SELECT * FROM ({s}) AS q LIMIT {PREVIEW_ROWS}")
    return {"total_rows": total, "preview": mask_pii(preview), "preview_rows": len(preview)}


def validate_audience_sql(sql: str) -> int:
    """Platform-side validation of an agent's final audience query."""
    s = check_sql(sql)
    try:
        with db.agent().cursor() as cur:
            cur.execute(f"SELECT * FROM ({s}) AS q LIMIT 0")
            names = [d.name for d in cur.description]
    except Exception as e:  # surfaced to the agent so it can fix its SQL
        raise ToolInputError(f"Audience SQL failed to execute: {e}") from e
    if "customer_id" not in names:
        raise ToolInputError("Audience SQL must return a `customer_id` column.")
    dupes = agent_query(f"SELECT count(*) - count(DISTINCT customer_id) AS d FROM ({s}) AS q")[0]["d"]
    if dupes:
        raise ToolInputError(f"Audience SQL returns {dupes} duplicate customer_id rows; use DISTINCT or GROUP BY.")
    n = agent_query(f"SELECT count(*) AS n FROM ({s}) AS q")[0]["n"]
    if n == 0:
        raise ToolInputError("Audience is empty; revisit the filters.")
    return n


def audience_profile(sql: str) -> dict:
    s = check_sql(sql)
    base = f"SELECT DISTINCT customer_id FROM ({s}) AS a"
    size = agent_query(f"SELECT count(*) AS n FROM ({base}) AS b")[0]["n"]
    by_country = agent_query(
        f"""SELECT c.country, count(*) AS n FROM warehouse.customers c
            JOIN ({base}) a USING (customer_id) GROUP BY 1 ORDER BY 2 DESC LIMIT 5"""
    )
    by_tier = agent_query(
        f"""SELECT c.plan_tier, count(*) AS n FROM warehouse.customers c
            JOIN ({base}) a USING (customer_id) GROUP BY 1 ORDER BY 2 DESC"""
    )
    spend = agent_query(
        f"""SELECT round(avg(t.ltv), 2) AS avg_lifetime_value_usd,
                   round(avg(t.days_since), 0) AS avg_days_since_last_order
            FROM (SELECT o.customer_id, sum(o.amount_usd) AS ltv,
                         current_date - max(o.order_date) AS days_since
                  FROM warehouse.orders o JOIN ({base}) a USING (customer_id)
                  GROUP BY 1) t"""
    )[0]
    top_categories = agent_query(
        f"""SELECT o.category, count(*) AS orders FROM warehouse.orders o
            JOIN ({base}) a USING (customer_id) GROUP BY 1 ORDER BY 2 DESC LIMIT 3"""
    )
    return {"size": size, "top_countries": by_country, "plan_tiers": by_tier,
            "top_categories": top_categories, **spend}


# ---------------------------------------------------------------------------
# Output validation for terminal tools (platform-side, deterministic)
# ---------------------------------------------------------------------------
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_PHONE_RE = re.compile(
    r"\+\d{1,3}[\s.-]?\d{3}[\s.-]?\d{3,4}(?:[\s.-]?\d{4})?"   # international: +1-555-0042, +44 20 7946 0958
    r"|\(?\b\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b"                 # US: (555) 123-4567, 555.123.4567
)
_MERGE_TAG_RE = re.compile(r"{{\s*([^}]*?)\s*}}")
ALLOWED_MERGE_TAGS = {"first_name"}
MIN_VARIANTS, MAX_VARIANTS = 2, 3


def contains_pii(text: str) -> bool:
    return bool(_EMAIL_RE.search(text) or _PHONE_RE.search(text))


def customer_facing_text(campaign: dict) -> str:
    parts = [campaign.get("subject", "")]
    for v in campaign.get("variants", []):
        parts += [v.get("name", ""), v.get("body", "")]
    return "\n".join(parts)


def validate_plan(plan: dict) -> dict:
    for field_ in ("objective", "audience_brief", "success_metric"):
        if not str(plan.get(field_, "")).strip():
            raise ToolInputError(f"Plan field `{field_}` must not be empty.")
    channels = plan.get("channels") or []
    if not channels:
        raise ToolInputError("Plan must name at least one channel.")
    if len(set(channels)) != len(channels):
        raise ToolInputError("Plan channels must not repeat.")
    return plan


def validate_campaign(campaign: dict, allowed_channels: list[str]) -> dict:
    variants = campaign.get("variants") or []
    if not MIN_VARIANTS <= len(variants) <= MAX_VARIANTS:
        raise ToolInputError(f"Provide {MIN_VARIANTS}-{MAX_VARIANTS} variants; got {len(variants)}.")
    if not str(campaign.get("subject", "")).strip():
        raise ToolInputError("`subject` must not be empty.")
    names = [v.get("name", "").strip() for v in variants]
    if any(not n for n in names) or len(set(names)) != len(names):
        raise ToolInputError("Each variant needs a unique, non-empty name.")
    if any(not v.get("body", "").strip() for v in variants):
        raise ToolInputError("Variant bodies must not be empty.")
    if campaign.get("channel") not in allowed_channels:
        raise ToolInputError(f"Channel `{campaign.get('channel')}` is not in the plan's channels {allowed_channels}.")
    text = customer_facing_text(campaign)
    if contains_pii(text):
        raise ToolInputError("Copy contains an email address or phone number; remove all contact details.")
    bad_tags = {t for t in _MERGE_TAG_RE.findall(text) if t not in ALLOWED_MERGE_TAGS}
    if bad_tags:
        raise ToolInputError(f"Merge tags {sorted(bad_tags)} are not allowed; only {sorted(ALLOWED_MERGE_TAGS)}.")
    return campaign


def hard_violations(checks: dict, channel: str) -> list[str]:
    """Rules the platform enforces regardless of any agent's verdict."""
    out = []
    if checks["members_without_marketing_opt_in"]:
        out.append(f"{checks['members_without_marketing_opt_in']} audience members lack marketing consent")
    if channel == "email" and checks["members_who_unsubscribed"]:
        out.append(f"{checks['members_who_unsubscribed']} audience members unsubscribed from email")
    if checks["pii_detected_in_copy"]:
        out.append("campaign copy contains contact details")
    return out


def policy_checks(sql: str, campaign: dict) -> dict:
    """Deterministic compliance checks the reviewer agent reasons over."""
    s = check_sql(sql)
    base = f"SELECT DISTINCT customer_id FROM ({s}) AS a"
    opted_out = agent_query(
        f"""SELECT count(*) AS n FROM warehouse.customers c JOIN ({base}) a USING (customer_id)
            WHERE NOT c.marketing_opt_in"""
    )[0]["n"]
    unsubscribed = agent_query(
        f"""SELECT count(DISTINCT e.customer_id) AS n FROM warehouse.email_events e
            JOIN ({base}) a USING (customer_id) WHERE e.event_type = 'unsubscribe'"""
    )[0]["n"]
    pii_in_copy = contains_pii(customer_facing_text(campaign))
    return {
        "audience_size": agent_query(f"SELECT count(*) AS n FROM ({base}) b")[0]["n"],
        "members_without_marketing_opt_in": opted_out,
        "members_who_unsubscribed": unsubscribed,
        "pii_detected_in_copy": pii_in_copy,
        "rules": [
            "Members without marketing_opt_in must be 0 (consent).",
            "Members who unsubscribed must be 0 for email (CAN-SPAM/GDPR).",
            "Campaign copy must not contain emails or phone numbers.",
        ],
    }


# ---------------------------------------------------------------------------
# Execution wrapper: every call is traced, guardrail denials are recorded
# ---------------------------------------------------------------------------
@dataclass
class ToolOutcome:
    content: str
    is_error: bool = False
    terminal_output: dict | None = None
    denied_by: str | None = None
    meta: dict = field(default_factory=dict)


def deny_unknown_tool(name: str, args: dict, *, run_id, agent: str) -> ToolOutcome:
    """A call to a tool outside the agent's toolset is refused AND audited."""
    outcome = ToolOutcome(content=f"Tool `{name}` is not available to this agent.", is_error=True,
                          denied_by="tool.not_permitted")
    db.q("""INSERT INTO platform.tool_calls (run_id, agent, tool, input, output, is_error, denied_by, latency_ms)
            VALUES (%s,%s,%s,%s,%s,true,%s,0)""",
         (run_id, agent, name, db.jsonb(args), outcome.content, outcome.denied_by))
    return outcome


def execute(tool: Tool, args: dict, *, run_id, agent: str) -> ToolOutcome:
    started = time.monotonic()
    try:
        result = tool.fn(**args)
        if tool.permission == "terminal":
            outcome = ToolOutcome(content="Accepted.", terminal_output=result if isinstance(result, dict) else args)
        else:
            outcome = ToolOutcome(content=json.dumps(result, default=str))
    except GuardrailViolation as e:
        outcome = ToolOutcome(content=f"Blocked by policy `{e.policy}`: {e}", is_error=True, denied_by=e.policy)
    except ToolInputError as e:
        outcome = ToolOutcome(content=f"Error: {e}", is_error=True)
    except Exception as e:  # database errors etc. - let the agent see and recover
        outcome = ToolOutcome(content=f"Error: {type(e).__name__}: {e}", is_error=True)

    db.q(
        """INSERT INTO platform.tool_calls (run_id, agent, tool, input, output, is_error, denied_by, latency_ms)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (run_id, agent, tool.name, db.jsonb(args), outcome.content[:4000], outcome.is_error,
         outcome.denied_by, int((time.monotonic() - started) * 1000)),
    )
    return outcome
