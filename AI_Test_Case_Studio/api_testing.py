"""API Testing module for Scout: AI-assisted, black-box REST API testing. Ported from the
standalone "ai-api-tester" Node.js tool into Scout's own Python/Streamlit architecture so it runs
as a native module - same auth/entitlements, same background-job pattern (bg_jobs.py) so a run
survives switching tabs, same BYOK AI provider Scout already uses elsewhere (no separate API key
needed for the optional AI layer).

Given a base URL - with an OpenAPI/Swagger spec if available, or none at all - this runs:
  - API chaining: creates one real resource per resource group so later id-based calls
    (GET/PUT/DELETE .../{id}) exercise something that actually exists instead of a guessed id
  - Contract testing: does the API return the status codes/response shapes the spec declares?
  - Negative testing: invalid/boundary/malformed values in every required field - checks the API
    rejects them with a clean 4xx instead of crashing (5xx) or silently accepting them (2xx)
  - OWASP API Security Top 10 (2023) heuristic black-box checks: BOLA, broken authentication,
    excessive data exposure, unrestricted resource consumption (rate limiting), mass assignment,
    SSRF, security misconfiguration, SQLi/NoSQLi/XSS injection, improper assets management
  - Cache behavior and conditional-GET support
  - Sustained-load latency drift (a proxy for server-side resource/memory leaks)
  - An optional AI layer (uses whatever provider/key is set on the Settings page) that proposes
    extra business-logic test ideas, scans a sample of responses for anomalies, and writes a short
    executive summary for the report

Split out of app.py; imported and called from app.py's nav router, same as chaos.py/pentest.py/
automation.py/perf_testing.py.

IMPORTANT - this tool sends real requests, including negative/injection/mass-assignment payloads,
burst/sustained load traffic, and (if chaining is enabled) creates real data on the target system.
Only point it at systems you're authorized to test, and prefer a staging environment over
production. See render_api_testing_page()'s consent checkbox and the "Known limitations" section
at the bottom of every report.
"""
import base64
import csv as csv_module
import io
import json
import re
import time
from urllib.parse import urljoin, urlparse, quote, urlencode

import pandas as pd
import requests
import streamlit as st
import yaml
from jsonschema import Draft7Validator

import auth
import bg_jobs
from widget_persist import persist_widget, save_widget
from ai_client import call_model_text

REQUEST_TIMEOUT_MS_DEFAULT = 10000

# ---------------------------------------------------------------------------------------------
# Spec loading / normalization (ported from specLoader.js)
# ---------------------------------------------------------------------------------------------

def parse_spec_text(text):
    """Parses a spec that's already in memory as text (uploaded file or pasted), JSON or YAML."""
    trimmed = (text or "").strip()
    if not trimmed:
        return None
    if trimmed.startswith("{"):
        return json.loads(text)
    return yaml.safe_load(text)


def fetch_spec_from_url(spec_url, timeout_ms=REQUEST_TIMEOUT_MS_DEFAULT):
    resp = requests.get(spec_url, timeout=timeout_ms / 1000)
    if not resp.ok:
        raise RuntimeError(f"Failed to fetch spec from {spec_url}: HTTP {resp.status_code}")
    return parse_spec_text(resp.text)


def infer_base_url(spec):
    if not spec:
        return None
    # OpenAPI 3.x
    servers = spec.get("servers")
    if isinstance(servers, list) and servers:
        return servers[0].get("url")
    # Swagger 2.0
    if spec.get("host"):
        scheme = (spec.get("schemes") or ["https"])[0]
        base_path = spec.get("basePath") or ""
        return f"{scheme}://{spec['host']}{base_path}"
    return None


def _resolve_ref(spec, ref):
    if not ref or not isinstance(ref, str) or not ref.startswith("#/"):
        return None
    node = spec
    for part in ref[2:].split("/"):
        if node is None:
            return None
        node = node.get(part) if isinstance(node, dict) else None
    return node


def _deref(spec, node, seen=None):
    """Fully (recursively) resolves $ref nodes anywhere in a schema tree so the result is safe to
    hand to a JSON Schema validator without it needing to know about the original document."""
    seen = seen or frozenset()
    if isinstance(node, list):
        return [_deref(spec, item, seen) for item in node]
    if isinstance(node, dict):
        if "$ref" in node:
            ref = node["$ref"]
            if ref in seen:
                return {}  # avoid infinite recursion on circular refs
            resolved = _resolve_ref(spec, ref)
            if resolved is None:
                return {}
            return _deref(spec, resolved, seen | {ref})
        return {k: _deref(spec, v, seen) for k, v in node.items()}
    return node


def normalize_operations(spec):
    """Normalizes an OpenAPI 2.0/3.0/3.1 spec into a flat list of operations the rest of this
    module can iterate over regardless of spec version."""
    operations = []
    if not spec or not isinstance(spec.get("paths"), dict):
        return operations

    is_v3 = bool(spec.get("openapi"))

    for raw_path, path_item in spec["paths"].items():
        if not isinstance(path_item, dict):
            continue
        path_level_params = path_item.get("parameters") if isinstance(path_item.get("parameters"), list) else []

        for method in ["get", "post", "put", "patch", "delete", "head", "options"]:
            op = path_item.get(method)
            if not op:
                continue

            parameters = []
            for p in [*path_level_params, *(op.get("parameters") or [])]:
                resolved = _deref(spec, p) or p
                parameters.append({
                    "name": resolved.get("name"),
                    "in": resolved.get("in"),
                    "required": bool(resolved.get("required")),
                    "schema": _deref(spec, resolved.get("schema")) if is_v3 else resolved,
                })

            request_body_schema = None
            if is_v3 and op.get("requestBody"):
                rb = _deref(spec, op["requestBody"])
                content = rb.get("content") if isinstance(rb, dict) else None
                json_content = None
                if isinstance(content, dict):
                    json_content = content.get("application/json") or (list(content.values())[0] if content else None)
                if isinstance(json_content, dict) and json_content.get("schema"):
                    request_body_schema = _deref(spec, json_content["schema"])
            elif not is_v3:
                body_param = next((p for p in parameters if p.get("in") == "body"), None)
                if body_param:
                    request_body_schema = body_param.get("schema")

            responses = {}
            for status_code, resp_def in (op.get("responses") or {}).items():
                resolved_resp = _deref(spec, resp_def)
                schema = None
                if is_v3 and isinstance(resolved_resp, dict) and resolved_resp.get("content"):
                    content = resolved_resp["content"]
                    json_content = content.get("application/json") or (list(content.values())[0] if content else None)
                    if isinstance(json_content, dict) and json_content.get("schema"):
                        schema = _deref(spec, json_content["schema"])
                elif not is_v3 and isinstance(resolved_resp, dict) and resolved_resp.get("schema"):
                    schema = _deref(spec, resolved_resp["schema"])
                responses[str(status_code)] = {"schema": schema, "description": resolved_resp.get("description") if isinstance(resolved_resp, dict) else None}

            operations.append({
                "path": raw_path,
                "method": method.upper(),
                "operationId": op.get("operationId") or f"{method}_{raw_path}",
                "summary": op.get("summary") or "",
                "parameters": parameters,
                "requestBodySchema": request_body_schema,
                "responses": responses,
                "security": op.get("security") or spec.get("security") or [],
                "tags": op.get("tags") or [],
            })

    return operations


def resolve_base_url(url, spec_server_url):
    """A spec's server URL is often relative (e.g. servers: [{url: "/api/v3"}]). An explicit
    `url` overrides an absolute spec server URL (the escape hatch for staging vs. prod); a
    relative one gets anchored to `url` as the origin instead of being silently discarded."""
    if not spec_server_url:
        return url or None
    if re.match(r"^https?://", spec_server_url, re.IGNORECASE):
        return url or spec_server_url
    if not url:
        return spec_server_url
    try:
        anchored = url if url.endswith("/") else url + "/"
        return urljoin(anchored, spec_server_url.lstrip("/")).rstrip("/")
    except Exception:
        return url


# ---------------------------------------------------------------------------------------------
# Sample / negative value generation (ported from sampleGenerator.js)
# ---------------------------------------------------------------------------------------------

def sample_from_schema(schema, depth=0):
    if not schema or depth > 5:
        return "sample"
    if "example" in schema:
        return schema["example"]
    if "default" in schema:
        return schema["default"]
    enum_vals = schema.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        return enum_vals[0]

    t = schema.get("type")
    if t == "string":
        fmt = schema.get("format")
        if fmt == "email":
            return "test.user@example.com"
        if fmt == "date":
            return "2024-01-01"
        if fmt == "date-time":
            return "2024-01-01T00:00:00Z"
        if fmt == "uuid":
            return "3fa85f64-5717-4562-b3fc-2c963f66afa6"
        return "sample_string"
    if t == "integer":
        return schema["minimum"] if "minimum" in schema else 1
    if t == "number":
        return schema["minimum"] if "minimum" in schema else 1.0
    if t == "boolean":
        return True
    if t == "array":
        return [sample_from_schema(schema.get("items"), depth + 1)]
    # object / default
    if schema.get("properties"):
        return {k: sample_from_schema(v, depth + 1) for k, v in schema["properties"].items()}
    return {}


def negative_candidates_for_schema(schema):
    """Returns a list of {label, value} invalid/boundary candidates for a given schema."""
    if not schema:
        return []
    candidates = [{"label": "null value", "value": None}]
    t = schema.get("type")
    if t == "string":
        candidates += [
            {"label": "empty string", "value": ""},
            {"label": "very long string (10k chars)", "value": "A" * 10000},
            {"label": "wrong type (number instead of string)", "value": 12345},
            {"label": "sql injection payload", "value": "' OR '1'='1'; --"},
            {"label": "xss payload", "value": "<script>alert(1)</script>"},
            {"label": "unicode / emoji", "value": "\U0001F600\U0001F680\U0001F4A5"},
        ]
        if schema.get("maxLength"):
            candidates.append({"label": "exceeds maxLength", "value": "A" * (schema["maxLength"] + 10)})
    elif t in ("integer", "number"):
        candidates += [
            {"label": "wrong type (string instead of number)", "value": "not_a_number"},
            {"label": "negative number", "value": -999999},
            {"label": "zero", "value": 0},
            {"label": "extremely large number", "value": 9e18},
            {"label": "float where integer expected", "value": 1.5},
        ]
        if "minimum" in schema:
            candidates.append({"label": "below minimum", "value": schema["minimum"] - 1})
        if "maximum" in schema:
            candidates.append({"label": "above maximum", "value": schema["maximum"] + 1})
    elif t == "boolean":
        candidates.append({"label": "wrong type (string instead of boolean)", "value": "true"})
    elif t == "array":
        candidates += [
            {"label": "empty array", "value": []},
            {"label": "wrong type (object instead of array)", "value": {}},
        ]
    else:
        candidates.append({"label": "wrong type (array instead of object)", "value": []})
    return candidates


def mutate_field(base_object, field_path, value):
    """Builds a full request body from schema, then applies one negative mutation to field_path."""
    clone = json.loads(json.dumps(base_object if base_object is not None else {}))
    parts = field_path.split(".")
    node = clone
    for part in parts[:-1]:
        if not isinstance(node.get(part), dict):
            node[part] = {}
        node = node[part]
    node[parts[-1]] = value
    return clone


# ---------------------------------------------------------------------------------------------
# Request builder (ported from requestBuilder.js)
# ---------------------------------------------------------------------------------------------

def build_happy_path_request(operation, chain_context=None):
    """Builds a "happy path" request (path/query params, headers, body) for a normalized
    operation, using schema-derived sample values by default. `chain_context` (real values
    captured from earlier "create" calls, see resolve_chain) takes priority over generated
    samples so a happy-path GET /pet/{petId} actually hits a pet that exists."""
    chain_context = chain_context or {}
    path_params, query_params, headers, value_sources = {}, {}, {}, {}

    for param in operation.get("parameters") or []:
        name = param.get("name")
        if not name:
            continue
        chained = chain_context.get(name)
        value = chained if chained is not None else sample_from_schema(param.get("schema"))
        source = "chained (real value from setup)" if chained is not None else "generated sample"

        if param.get("in") == "path":
            path_params[name] = value
            value_sources[f"path.{name}"] = source
        elif param.get("in") == "query" and param.get("required"):
            query_params[name] = value
            value_sources[f"query.{name}"] = source
        elif param.get("in") == "header" and param.get("required"):
            headers[name] = str(value)
            value_sources[f"header.{name}"] = source

    body = sample_from_schema(operation["requestBodySchema"]) if operation.get("requestBodySchema") else None
    return {"pathParams": path_params, "queryParams": query_params, "headers": headers, "body": body, "valueSources": value_sources}


# ---------------------------------------------------------------------------------------------
# HTTP client (ported from httpClient.js) - thin `requests` wrapper, normalized response shape
# ---------------------------------------------------------------------------------------------

def build_url(base_url, path, path_params=None, query_params=None):
    full_path = path or ""
    for key, value in (path_params or {}).items():
        full_path = full_path.replace("{" + key + "}", quote(str(value), safe=""))
    base = base_url if base_url.endswith("/") else base_url + "/"
    url = urljoin(base, full_path.lstrip("/"))
    clean_query = {k: v for k, v in (query_params or {}).items() if v is not None}
    if clean_query:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urlencode(clean_query)}"
    return url


def apply_auth(headers, auth_cfg):
    if not auth_cfg:
        return headers
    if auth_cfg.get("type") == "bearer" and auth_cfg.get("token"):
        headers["Authorization"] = f"Bearer {auth_cfg['token']}"
    elif auth_cfg.get("type") == "apiKey" and auth_cfg.get("headerName") and auth_cfg.get("value"):
        headers[auth_cfg["headerName"]] = auth_cfg["value"]
    elif auth_cfg.get("type") == "basic" and auth_cfg.get("username"):
        token = base64.b64encode(f"{auth_cfg['username']}:{auth_cfg.get('password') or ''}".encode()).decode()
        headers["Authorization"] = f"Basic {token}"
    return headers


def http_request(base_url=None, path=None, url=None, method="GET", path_params=None,
                  query_params=None, headers=None, body=None, auth_cfg=None, timeout_ms=REQUEST_TIMEOUT_MS_DEFAULT):
    """Builds request from base URL + path (with param substitution), applies auth, times the
    round trip, and normalizes the response so every test function works with the same shape."""
    final_url = url or build_url(base_url, path, path_params, query_params)
    final_headers = apply_auth({"Accept": "application/json", **(headers or {})}, auth_cfg)

    send_body = None
    if body is not None and method.upper() not in ("GET", "HEAD"):
        send_body = body if isinstance(body, str) else json.dumps(body)
        if "Content-Type" not in final_headers:
            final_headers["Content-Type"] = "application/json"

    started = time.monotonic()
    try:
        resp = requests.request(method, final_url, headers=final_headers, data=send_body,
                                 timeout=max(timeout_ms, 1) / 1000)
        time_ms = (time.monotonic() - started) * 1000
        resp_headers = dict(resp.headers)
        raw_body = resp.text
        parsed_body = None
        ctype = resp_headers.get("Content-Type") or resp_headers.get("content-type") or ""
        if "application/json" in ctype and raw_body:
            try:
                parsed_body = json.loads(raw_body)
            except Exception:
                parsed_body = None
        return {
            "ok": True, "url": final_url, "method": method, "sentHeaders": final_headers,
            "sentBody": send_body, "status": resp.status_code, "statusText": resp.reason,
            "headers": resp_headers, "body": parsed_body, "rawBody": raw_body,
            "timeMs": time_ms, "error": None,
        }
    except requests.exceptions.Timeout:
        return {
            "ok": False, "url": final_url, "method": method, "sentHeaders": final_headers, "sentBody": send_body,
            "status": None, "statusText": None, "headers": {}, "body": None, "rawBody": "",
            "timeMs": (time.monotonic() - started) * 1000, "error": f"Timeout after {timeout_ms}ms",
        }
    except Exception as e:
        return {
            "ok": False, "url": final_url, "method": method, "sentHeaders": final_headers, "sentBody": send_body,
            "status": None, "statusText": None, "headers": {}, "body": None, "rawBody": "",
            "timeMs": (time.monotonic() - started) * 1000, "error": str(e),
        }


def _safe_parse_body(sent_body):
    if not isinstance(sent_body, str):
        return sent_body
    try:
        return json.loads(sent_body)
    except Exception:
        return sent_body


def build_snapshot(res, extra=None):
    """Builds the {request, response} pair attached to a finding so the UI can show the complete
    request/response - headers actually sent (including Authorization/API-key), body, response
    status/headers/body, and timing."""
    extra = extra or {}
    if not res:
        return {"request": None, "response": None}
    req = {
        "method": res.get("method"), "url": res.get("url"),
        "headers": res.get("sentHeaders") or {},
        "body": _safe_parse_body(res.get("sentBody")) if res.get("sentBody") is not None else None,
    }
    req.update(extra.get("request") or {})
    resp = {
        "status": res.get("status"), "statusText": res.get("statusText"),
        "headers": res.get("headers") or {},
        "body": res.get("body") if res.get("body") is not None else (res.get("rawBody") or None),
        "timeMs": res.get("timeMs"), "error": res.get("error"),
    }
    resp.update(extra.get("response") or {})
    return {"request": req, "response": resp}


def build_auth_config(auth_type, bearer_token=None, api_key_header=None, api_key_value=None,
                       basic_user=None, basic_pass=None):
    if auth_type == "Bearer token" and bearer_token:
        return {"type": "bearer", "token": bearer_token}
    if auth_type == "API key header" and api_key_header and api_key_value:
        return {"type": "apiKey", "headerName": api_key_header, "value": api_key_value}
    if auth_type == "Basic auth" and basic_user:
        return {"type": "basic", "username": basic_user, "password": basic_pass}
    return None


# ---------------------------------------------------------------------------------------------
# API chaining (ported from chaining.js)
# ---------------------------------------------------------------------------------------------

def _resource_key_for_op(op):
    if op.get("tags"):
        return op["tags"][0]
    segments = [s for s in (op.get("path") or "").split("/") if s]
    return segments[0] if segments else "root"


def _has_path_params(op):
    return any(p.get("in") == "path" for p in (op.get("parameters") or []))


def resolve_chain(base_url, operations, auth_cfg, timeout_ms):
    """For each resource (grouped by tag, or first path segment), finds the simplest POST-with-
    no-path-params "create" operation, actually calls it, and mines the response for values
    matching path-param names used elsewhere in that group - so downstream tests hit a real
    record instead of a guessed id. Best-effort: resources with no discoverable create operation
    just fall back to generated samples. Creates real data on the target system - no cleanup."""
    context = {}
    chain_log = []

    groups = {}
    for op in operations:
        groups.setdefault(_resource_key_for_op(op), []).append(op)

    for resource_key, ops in groups.items():
        param_names = set()
        for op in ops:
            for p in op.get("parameters") or []:
                if p.get("in") == "path":
                    param_names.add(p["name"])
        if not param_names:
            continue

        create_candidates = sorted(
            [op for op in ops if op["method"] == "POST" and not _has_path_params(op)],
            key=lambda o: len(o["path"]),
        )
        if not create_candidates:
            continue
        create_op = create_candidates[0]

        try:
            built = build_happy_path_request(create_op, context)
            body = built["body"]
            res = http_request(base_url=base_url, path=create_op["path"], method="POST",
                                path_params={}, query_params={}, headers={}, body=body,
                                auth_cfg=auth_cfg, timeout_ms=timeout_ms)

            chain_log.append({
                "resource": resource_key,
                "createOperation": f"POST {create_op['path']}",
                "request": {"method": "POST", "url": res["url"], "body": body},
                "response": {"status": res["status"], "body": res.get("body") or res.get("rawBody")},
                "error": None,
            })

            if not res["ok"] or not res["status"] or res["status"] < 200 or res["status"] >= 300:
                continue

            response_body = res["body"] if isinstance(res.get("body"), dict) else {}
            for param_name in param_names:
                if param_name in context:
                    continue
                match_key = next((k for k in response_body if k.lower() == param_name.lower()), None)
                if match_key is not None and response_body[match_key] is not None:
                    context[param_name] = response_body[match_key]
                    continue
                if response_body.get("id") is not None and re.search(r"id$", param_name, re.I):
                    context[param_name] = response_body["id"]
                    continue
                if isinstance(body, dict):
                    body_match_key = next((k for k in body if k.lower() == param_name.lower()), None)
                    if body_match_key is not None and body[body_match_key] is not None:
                        context[param_name] = body[body_match_key]
        except Exception as e:
            chain_log.append({"resource": resource_key, "createOperation": f"POST {create_op['path']}", "error": str(e)})

    return context, chain_log


def chain_findings_from_log(chain_log):
    findings = []
    for entry in chain_log:
        if entry.get("error"):
            findings.append({
                "category": "chaining", "severity": "low", "endpoint": entry["createOperation"],
                "title": f"Chaining setup failed for resource '{entry['resource']}'", "detail": entry["error"],
            })
            continue
        resp = entry.get("response") or {}
        created = resp.get("status") is not None and 200 <= resp["status"] < 300
        if created:
            findings.append({
                "category": "chaining", "severity": "info", "endpoint": entry["createOperation"],
                "title": f"Created a real '{entry['resource']}' resource for chaining",
                "detail": "Response captured and reused for matching path params on other operations for this "
                          "resource, so those tests hit something that actually exists instead of a guessed id.",
                "pass": True, "request": entry.get("request"), "response": resp,
            })
        else:
            findings.append({
                "category": "chaining", "severity": "medium", "endpoint": entry["createOperation"],
                "title": f"Chaining setup for resource '{entry['resource']}' did not succeed "
                         f"(HTTP {resp.get('status', '?')})",
                "detail": f"The create request meant to seed a real id for '{entry['resource']}' failed, so "
                          "downstream tests for this resource fall back to generated sample values.",
                "pass": False, "request": entry.get("request"), "response": resp,
            })
    return findings


# ---------------------------------------------------------------------------------------------
# Contract testing (ported from contractTests.js + schemaValidator.js)
# ---------------------------------------------------------------------------------------------

def validate_against_schema(schema, data):
    if not schema:
        return True, []
    try:
        validator = Draft7Validator(schema)
        errors = sorted(validator.iter_errors(data), key=str)
        if not errors:
            return True, []
        return False, [f"{'/'.join(str(p) for p in e.path) or '(root)'} {e.message}" for e in errors]
    except Exception as e:
        return False, [f"Schema compile error: {e}"]


def run_contract_tests(base_url, operations, auth_cfg, timeout_ms, chain_context=None):
    findings = []
    for op in operations:
        built = build_happy_path_request(op, chain_context)
        res = http_request(base_url=base_url, path=op["path"], method=op["method"],
                            path_params=built["pathParams"], query_params=built["queryParams"],
                            headers=built["headers"], body=built["body"], auth_cfg=auth_cfg, timeout_ms=timeout_ms)
        label = f"{op['method']} {op['path']}"
        snapshot = build_snapshot(res, {"request": {"valueSources": built["valueSources"]}})

        if not res["ok"]:
            findings.append({"category": "contract", "severity": "high", "endpoint": label,
                              "title": "Request failed / no response", "detail": res["error"], **snapshot})
            continue

        declared_codes = list((op.get("responses") or {}).keys())
        status_str = str(res["status"])
        code_declared = (status_str in declared_codes or "default" in declared_codes or
                         any(c.endswith("XX") and c[0] == status_str[0] for c in declared_codes))

        if declared_codes and not code_declared:
            findings.append({
                "category": "contract", "severity": "medium", "endpoint": label,
                "title": "Undocumented status code returned",
                "detail": f"Spec declares {declared_codes} but API returned {res['status']}.", **snapshot,
            })

        resp_def = (op.get("responses") or {}).get(status_str) or (op.get("responses") or {}).get("default")
        if resp_def and resp_def.get("schema") and res.get("body") is not None:
            valid, errors = validate_against_schema(resp_def["schema"], res["body"])
            if not valid:
                findings.append({
                    "category": "contract", "severity": "medium", "endpoint": label,
                    "title": "Response body does not match declared schema",
                    "detail": "; ".join(errors), **snapshot,
                })

        is_success = res["status"] is not None and res["status"] < 400
        findings.append({
            "category": "contract", "severity": "info" if is_success else "high", "endpoint": label,
            "title": "Happy-path request completed" if is_success else f"Happy-path request failed (HTTP {res['status']})",
            "detail": (f"HTTP {res['status']} in {res['timeMs']:.0f}ms" if is_success else
                       f"Sent a valid, spec-conformant request but got HTTP {res['status']} in {res['timeMs']:.0f}ms "
                       "instead of a success response. This may be a real bug, an auth/setup issue, or generated/"
                       "chained sample data that doesn't satisfy the API's real business rules."),
            "pass": is_success, **snapshot,
        })
    return findings


# ---------------------------------------------------------------------------------------------
# Negative testing (ported from negativeTests.js)
# ---------------------------------------------------------------------------------------------

def _evaluate_negative_result(op, mutation_label, res, value_sources):
    label = f"{op['method']} {op['path']}"
    snapshot = build_snapshot(res, {"request": {"valueSources": value_sources}})
    if not res["ok"]:
        return {"category": "negative", "severity": "low", "endpoint": label,
                "title": f"No response for {mutation_label}", "detail": res["error"], **snapshot}
    if res["status"] is not None and res["status"] >= 500:
        return {"category": "negative", "severity": "high", "endpoint": label,
                "title": "Server error (5xx) triggered by malformed input",
                "detail": f"{mutation_label} -> HTTP {res['status']}. Unhandled exceptions on bad input are a "
                          "robustness/security risk.", **snapshot}
    if res["status"] is not None and 200 <= res["status"] < 300:
        return {"category": "negative", "severity": "medium", "endpoint": label,
                "title": f"Invalid input accepted (HTTP {res['status']})",
                "detail": f"{mutation_label} was accepted instead of being rejected with a 4xx validation error.",
                **snapshot}
    return {"category": "negative", "severity": "info", "endpoint": label,
            "title": "Handled malformed input correctly", "detail": f"{mutation_label} -> HTTP {res['status']}",
            "pass": True, **snapshot}


def run_negative_tests(base_url, operations, auth_cfg, timeout_ms, chain_context=None, max_per_operation=6):
    findings = []
    for op in operations:
        base = build_happy_path_request(op, chain_context)
        tries_used = 0

        for param in op.get("parameters") or []:
            if tries_used >= max_per_operation:
                break
            if not param.get("required"):
                continue
            for candidate in negative_candidates_for_schema(param.get("schema"))[:2]:
                if tries_used >= max_per_operation:
                    break
                tries_used += 1
                path_params = dict(base["pathParams"])
                query_params = dict(base["queryParams"])
                if param["in"] == "path":
                    path_params[param["name"]] = candidate["value"]
                elif param["in"] == "query":
                    query_params[param["name"]] = candidate["value"]
                else:
                    continue
                res = http_request(base_url=base_url, path=op["path"], method=op["method"],
                                    path_params=path_params, query_params=query_params,
                                    headers=base["headers"], body=base["body"], auth_cfg=auth_cfg, timeout_ms=timeout_ms)
                findings.append(_evaluate_negative_result(
                    op, f"param '{param['name']}' = {candidate['label']}", res,
                    {**base["valueSources"], f"{param['in']}.{param['name']}": f"mutated to {candidate['label']} (negative test)"},
                ))

        req_schema = op.get("requestBodySchema")
        if req_schema and req_schema.get("properties"):
            for field_name, field_schema in req_schema["properties"].items():
                if tries_used >= max_per_operation:
                    break
                for candidate in negative_candidates_for_schema(field_schema)[:2]:
                    if tries_used >= max_per_operation:
                        break
                    tries_used += 1
                    mutated_body = mutate_field(base["body"], field_name, candidate["value"])
                    res = http_request(base_url=base_url, path=op["path"], method=op["method"],
                                        path_params=base["pathParams"], query_params=base["queryParams"],
                                        headers=base["headers"], body=mutated_body, auth_cfg=auth_cfg, timeout_ms=timeout_ms)
                    findings.append(_evaluate_negative_result(
                        op, f"body field '{field_name}' = {candidate['label']}", res,
                        {**base["valueSources"], f"body.{field_name}": f"mutated to {candidate['label']} (negative test)"},
                    ))
    return findings


# ---------------------------------------------------------------------------------------------
# OWASP API Security Top 10 checks (ported from securityTests.js)
# ---------------------------------------------------------------------------------------------

SENSITIVE_FIELD_NAMES = ["password", "passwd", "secret", "token", "api_key", "apikey", "ssn",
                          "credit_card", "creditcard", "cvv", "private_key", "access_token"]
SQL_ERROR_SIGNS = ["sql syntax", "sqlstate", "ora-", "odbc", "sqlite error", "postgresql error",
                   "you have an error in your sql", "unclosed quotation mark"]
COMMON_EXPOSED_PATHS = ["/.env", "/swagger.json", "/swagger-ui.html", "/api-docs", "/v2/api-docs",
                         "/actuator", "/actuator/health", "/actuator/env", "/debug", "/admin",
                         "/.git/config", "/server-status", "/metrics"]


def _find_sensitive_keys(obj, path="", depth=0, acc=None):
    acc = acc if acc is not None else []
    if depth > 4 or obj is None or not isinstance(obj, dict):
        return acc
    for key, value in obj.items():
        lower = key.lower()
        if any(s in lower for s in SENSITIVE_FIELD_NAMES):
            acc.append(f"{path}.{key}" if path else key)
        if isinstance(value, dict):
            _find_sensitive_keys(value, f"{path}.{key}" if path else key, depth + 1, acc)
    return acc


def _check_bola(base_url, operations, auth_cfg, timeout_ms, findings, chain_context):
    for op in operations:
        id_param = next((p for p in (op.get("parameters") or [])
                          if p.get("in") == "path" and re.search(r"id$", p.get("name") or "", re.I)), None)
        if not id_param:
            continue
        base = build_happy_path_request(op, chain_context)
        for alt_id in ["1", "2", "999999", "0"]:
            path_params = {**base["pathParams"], id_param["name"]: alt_id}
            res = http_request(base_url=base_url, path=op["path"], method=op["method"],
                                path_params=path_params, query_params=base["queryParams"],
                                headers=base["headers"], body=base["body"], auth_cfg=auth_cfg, timeout_ms=timeout_ms)
            if res["ok"] and res["status"] is not None and 200 <= res["status"] < 300:
                findings.append({
                    "category": "security-owasp-api1-bola", "severity": "medium",
                    "endpoint": f"{op['method']} {op['path']}",
                    "title": "Possible Broken Object Level Authorization (BOLA)",
                    "detail": f"Requesting {id_param['name']}={alt_id} returned HTTP {res['status']}. Manually "
                              "verify this record belongs to the authenticated caller - true BOLA testing "
                              "requires comparing responses across two different users' tokens.",
                    **build_snapshot(res, {"request": {"valueSources": {**base["valueSources"], f"path.{id_param['name']}": f"overridden to {alt_id} (BOLA probe)"}}}),
                })
                break


def _check_broken_auth(base_url, operations, auth_cfg, timeout_ms, findings, chain_context):
    if not auth_cfg:
        return
    for op in operations:
        if not op.get("security"):
            continue
        base = build_happy_path_request(op, chain_context)
        no_auth_res = http_request(base_url=base_url, path=op["path"], method=op["method"],
                                    path_params=base["pathParams"], query_params=base["queryParams"],
                                    headers=base["headers"], body=base["body"], auth_cfg=None, timeout_ms=timeout_ms)
        if no_auth_res["ok"] and no_auth_res["status"] is not None and 200 <= no_auth_res["status"] < 300:
            findings.append({
                "category": "security-owasp-api2-broken-auth", "severity": "high",
                "endpoint": f"{op['method']} {op['path']}",
                "title": "Endpoint accessible without authentication",
                "detail": f"Spec declares this operation requires auth, but request without credentials "
                          f"returned HTTP {no_auth_res['status']}.",
                **build_snapshot(no_auth_res, {"request": {"valueSources": base["valueSources"]}}),
            })

        tampered = None
        if auth_cfg.get("type") == "bearer":
            tampered = {"type": "bearer", "token": "invalid.tampered.token"}
        elif auth_cfg.get("type") == "apiKey":
            tampered = {"type": "apiKey", "headerName": auth_cfg.get("headerName"), "value": "tampered_value"}
        if tampered:
            bad_auth_res = http_request(base_url=base_url, path=op["path"], method=op["method"],
                                         path_params=base["pathParams"], query_params=base["queryParams"],
                                         headers=base["headers"], body=base["body"], auth_cfg=tampered, timeout_ms=timeout_ms)
            if bad_auth_res["ok"] and bad_auth_res["status"] is not None and 200 <= bad_auth_res["status"] < 300:
                findings.append({
                    "category": "security-owasp-api2-broken-auth", "severity": "high",
                    "endpoint": f"{op['method']} {op['path']}",
                    "title": "Endpoint accepts an invalid/tampered credential",
                    "detail": f"Request with a malformed token returned HTTP {bad_auth_res['status']} instead of 401.",
                    **build_snapshot(bad_auth_res, {"request": {"valueSources": base["valueSources"]}}),
                })


def _check_excessive_data_exposure(base_url, operations, auth_cfg, timeout_ms, findings, chain_context):
    for op in operations:
        if op["method"] != "GET":
            continue
        base = build_happy_path_request(op, chain_context)
        res = http_request(base_url=base_url, path=op["path"], method=op["method"],
                            path_params=base["pathParams"], query_params=base["queryParams"],
                            headers=base["headers"], auth_cfg=auth_cfg, timeout_ms=timeout_ms)
        if not res["ok"] or not res.get("body"):
            continue
        found = _find_sensitive_keys(res["body"] if isinstance(res["body"], dict) else {})
        if found:
            findings.append({
                "category": "security-owasp-api3-data-exposure", "severity": "high",
                "endpoint": f"{op['method']} {op['path']}",
                "title": "Response may expose sensitive fields",
                "detail": f"Found field(s) matching sensitive-name patterns: {', '.join(found)}. Confirm these "
                          "are intentionally exposed and properly masked/redacted.",
                **build_snapshot(res, {"request": {"valueSources": base["valueSources"]}}),
            })


def _check_mass_assignment(base_url, operations, auth_cfg, timeout_ms, findings, chain_context):
    injected_fields = {"isAdmin": True, "role": "admin", "is_admin": True, "admin": True, "balance": 999999}
    for op in operations:
        if op["method"] not in ("POST", "PUT", "PATCH") or not op.get("requestBodySchema"):
            continue
        base = build_happy_path_request(op, chain_context)
        mutated_body = {**(base["body"] or {}), **injected_fields}
        res = http_request(base_url=base_url, path=op["path"], method=op["method"],
                            path_params=base["pathParams"], query_params=base["queryParams"],
                            headers=base["headers"], body=mutated_body, auth_cfg=auth_cfg, timeout_ms=timeout_ms)
        if res["ok"] and isinstance(res.get("body"), dict):
            echoed = [k for k in injected_fields if k in res["body"] and res["body"][k]]
            if echoed:
                findings.append({
                    "category": "security-owasp-api6-mass-assignment", "severity": "high",
                    "endpoint": f"{op['method']} {op['path']}",
                    "title": "Possible mass assignment vulnerability",
                    "detail": f"Sending unexpected privileged field(s) [{', '.join(echoed)}] was accepted/echoed "
                              "back by the API.",
                    **build_snapshot(res, {"request": {"valueSources": {**base["valueSources"], "body.(injected fields)": "isAdmin/role/is_admin/admin/balance added on top of the sample body"}}}),
                })


def _check_security_misconfig(base_url, operations, auth_cfg, timeout_ms, findings, chain_context):
    if not operations:
        return
    op = operations[0]
    base = build_happy_path_request(op, chain_context)
    res = http_request(base_url=base_url, path=op["path"], method=op["method"],
                        path_params=base["pathParams"], query_params=base["queryParams"],
                        headers=base["headers"], body=base["body"], auth_cfg=auth_cfg, timeout_ms=timeout_ms)
    if not res["ok"]:
        return
    h = {k.lower(): v for k, v in (res.get("headers") or {}).items()}
    snapshot = build_snapshot(res, {"request": {"valueSources": base["valueSources"]}})
    label = f"{op['method']} {op['path']}"

    if h.get("access-control-allow-origin") == "*":
        findings.append({"category": "security-owasp-api8-misconfig", "severity": "medium", "endpoint": label,
                          "title": "Overly permissive CORS policy",
                          "detail": "Access-Control-Allow-Origin: * allows any origin to read responses. Confirm "
                                    "this is intentional for a public API.", **snapshot})
    if "x-content-type-options" not in h:
        findings.append({"category": "security-owasp-api8-misconfig", "severity": "low", "endpoint": label,
                          "title": "Missing X-Content-Type-Options header",
                          "detail": "Header not present; recommend setting 'nosniff' to prevent MIME-sniffing attacks.",
                          **snapshot})
    if base_url.startswith("https://") and "strict-transport-security" not in h:
        findings.append({"category": "security-owasp-api8-misconfig", "severity": "low", "endpoint": label,
                          "title": "Missing Strict-Transport-Security (HSTS) header",
                          "detail": "HSTS header not present on an HTTPS endpoint.", **snapshot})
    if h.get("server") or h.get("x-powered-by"):
        findings.append({"category": "security-owasp-api8-misconfig", "severity": "info", "endpoint": label,
                          "title": "Server/framework version disclosed in headers",
                          "detail": f"Server: {h.get('server', 'n/a')}, X-Powered-By: {h.get('x-powered-by', 'n/a')}. "
                                    "Consider suppressing these to reduce fingerprinting.", **snapshot})


def _check_exposed_assets(base_url, auth_cfg, timeout_ms, findings):
    for p in COMMON_EXPOSED_PATHS:
        res = http_request(base_url=base_url, path=p, method="GET", auth_cfg=None, timeout_ms=timeout_ms)
        if res["ok"] and res["status"] is not None and 200 <= res["status"] < 300:
            findings.append({
                "category": "security-owasp-api9-improper-assets", "severity": "medium", "endpoint": f"GET {p}",
                "title": "Potentially sensitive path is publicly accessible",
                "detail": f"HTTP {res['status']} returned without authentication. Verify this path is meant to be public.",
                **build_snapshot(res),
            })


def _check_injection_and_xss(base_url, operations, auth_cfg, timeout_ms, findings, chain_context):
    payloads = [
        {"kind": "sqli", "value": "' OR '1'='1"},
        {"kind": "sqli", "value": "1; DROP TABLE users;--"},
        {"kind": "nosqli", "value": '{"$ne": null}'},
        {"kind": "xss", "value": "<script>alert(1)</script>"},
        {"kind": "xss", "value": '"><img src=x onerror=alert(1)>'},
    ]
    for op in operations:
        string_params = [p for p in (op.get("parameters") or [])
                          if p.get("in") in ("query", "path") and
                          (not p.get("schema") or p["schema"].get("type") == "string" or not p["schema"].get("type"))]
        if not string_params:
            continue
        base = build_happy_path_request(op, chain_context)
        for param in string_params[:3]:
            for payload in payloads:
                path_params = dict(base["pathParams"])
                query_params = dict(base["queryParams"])
                if param["in"] == "path":
                    path_params[param["name"]] = payload["value"]
                else:
                    query_params[param["name"]] = payload["value"]
                res = http_request(base_url=base_url, path=op["path"], method=op["method"],
                                    path_params=path_params, query_params=query_params,
                                    headers=base["headers"], body=base["body"], auth_cfg=auth_cfg, timeout_ms=timeout_ms)
                if not res["ok"]:
                    continue
                body_text = (res.get("rawBody") or "").lower()
                overridden = {**base["valueSources"], f"{param['in']}.{param['name']}": f"overridden to injection payload {json.dumps(payload['value'])}"}
                label = f"{op['method']} {op['path']}"

                if payload["kind"] != "xss" and (
                    (res["status"] is not None and res["status"] >= 500) or any(s in body_text for s in SQL_ERROR_SIGNS)
                ):
                    findings.append({
                        "category": "security-owasp-api8-injection", "severity": "high", "endpoint": label,
                        "title": f"Possible {payload['kind'].upper()} injection",
                        "detail": f"Param '{param['name']}' with payload {json.dumps(payload['value'])} triggered "
                                  f"HTTP {res['status']}" + (" and a database error signature in the response" if any(s in body_text for s in SQL_ERROR_SIGNS) else "") + ".",
                        **build_snapshot(res, {"request": {"valueSources": overridden}}),
                    })
                if payload["kind"] == "xss" and res.get("rawBody") and payload["value"] in res["rawBody"]:
                    findings.append({
                        "category": "security-xss", "severity": "high", "endpoint": label,
                        "title": "Reflected XSS payload returned unescaped",
                        "detail": f"Param '{param['name']}' payload was reflected verbatim in the response body without encoding.",
                        **build_snapshot(res, {"request": {"valueSources": overridden}}),
                    })


def _check_ssrf(base_url, operations, auth_cfg, timeout_ms, findings, chain_context):
    ssrf_targets = ["http://169.254.169.254/latest/meta-data/", "http://localhost:22", "http://127.0.0.1:6379"]
    for op in operations:
        url_params = [p for p in (op.get("parameters") or []) if re.search(r"url|uri|callback|redirect|link|webhook", p.get("name") or "", re.I)]
        if not url_params:
            continue
        base = build_happy_path_request(op, chain_context)
        for param in url_params:
            for target in ssrf_targets:
                query_params = {**base["queryParams"], param["name"]: target}
                res = http_request(base_url=base_url, path=op["path"], method=op["method"],
                                    path_params=base["pathParams"], query_params=query_params,
                                    headers=base["headers"], body=base["body"], auth_cfg=auth_cfg, timeout_ms=timeout_ms)
                if res["ok"] and res["status"] is not None and 200 <= res["status"] < 300:
                    findings.append({
                        "category": "security-owasp-api7-ssrf", "severity": "medium",
                        "endpoint": f"{op['method']} {op['path']}",
                        "title": "Possible SSRF: server accepted an internal/metadata URL",
                        "detail": f"Param '{param['name']}' set to {target} returned HTTP {res['status']}. Confirm "
                                  "the server does not actually fetch attacker-supplied URLs server-side (true "
                                  "confirmation needs an out-of-band listener).",
                        **build_snapshot(res, {"request": {"valueSources": {**base["valueSources"], f"query.{param['name']}": f"overridden to SSRF probe target {target}"}}}),
                    })


def run_security_tests(base_url, operations, auth_cfg, timeout_ms, chain_context=None):
    findings = []
    _check_bola(base_url, operations, auth_cfg, timeout_ms, findings, chain_context)
    _check_broken_auth(base_url, operations, auth_cfg, timeout_ms, findings, chain_context)
    _check_excessive_data_exposure(base_url, operations, auth_cfg, timeout_ms, findings, chain_context)
    _check_mass_assignment(base_url, operations, auth_cfg, timeout_ms, findings, chain_context)
    _check_security_misconfig(base_url, operations, auth_cfg, timeout_ms, findings, chain_context)
    _check_exposed_assets(base_url, auth_cfg, timeout_ms, findings)
    _check_injection_and_xss(base_url, operations, auth_cfg, timeout_ms, findings, chain_context)
    _check_ssrf(base_url, operations, auth_cfg, timeout_ms, findings, chain_context)

    findings.append({
        "category": "security-owasp-api10-logging", "severity": "info", "endpoint": "(all)",
        "title": "Insufficient Logging & Monitoring not tested",
        "detail": "This requires access to server-side logs/alerting and cannot be assessed from black-box HTTP "
                  "testing. Review logging/alerting coverage manually.",
    })
    return findings


# ---------------------------------------------------------------------------------------------
# Rate limit / cache / sustained-load tests (ported from rateLimitTest.js, cacheTest.js,
# perfLeakTest.js) - burst concurrency uses ThreadPoolExecutor, matching Scout's Chaos Testing
# module's own concurrency pattern.
# ---------------------------------------------------------------------------------------------

import concurrent.futures  # noqa: E402  (grouped here, next to the burst-test code that uses it)


def run_rate_limit_test(base_url, operations, auth_cfg, timeout_ms, burst_size=25, chain_context=None):
    findings = []
    op = next((o for o in operations if o["method"] == "GET"), operations[0] if operations else None)
    if not op:
        return findings
    base = build_happy_path_request(op, chain_context)
    label = f"{op['method']} {op['path']}"

    def _one():
        return http_request(base_url=base_url, path=op["path"], method=op["method"],
                             path_params=base["pathParams"], query_params=base["queryParams"],
                             headers=base["headers"], auth_cfg=auth_cfg, timeout_ms=timeout_ms)

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(burst_size, 50)) as pool:
        futures = [pool.submit(_one) for _ in range(burst_size)]
        for f in concurrent.futures.as_completed(futures):
            results.append(f.result())

    status_counts = {}
    saw_rate_limit_header = False
    for r in results:
        key = str(r["status"]) if r["status"] is not None else "error"
        status_counts[key] = status_counts.get(key, 0) + 1
        h = {k.lower(): v for k, v in (r.get("headers") or {}).items()}
        if h.get("x-ratelimit-remaining") or h.get("ratelimit-remaining") or h.get("retry-after"):
            saw_rate_limit_header = True

    got_429 = bool(status_counts.get("429"))
    sample_snapshot = build_snapshot(results[0], {"request": {"valueSources": base["valueSources"]}}) if results else {}

    if not got_429 and not saw_rate_limit_header:
        findings.append({
            "category": "security-owasp-api4-rate-limit", "severity": "medium", "endpoint": label,
            "title": "No rate limiting observed",
            "detail": f"{burst_size} concurrent requests were sent; no HTTP 429 and no rate-limit headers were "
                      f"seen. Status distribution: {json.dumps(status_counts)}. This endpoint may be vulnerable "
                      "to resource-exhaustion / brute-force abuse. (A larger, sustained burst may be needed to "
                      "trigger limits on some APIs.)",
            **sample_snapshot,
        })
    else:
        findings.append({
            "category": "security-owasp-api4-rate-limit", "severity": "info", "endpoint": label,
            "title": "Rate limiting behavior detected",
            "detail": f"Status distribution across {burst_size} concurrent requests: {json.dumps(status_counts)}. "
                      f"Rate-limit headers present: {saw_rate_limit_header}.",
            "pass": True, **sample_snapshot,
        })
    return findings


def run_cache_tests(base_url, operations, auth_cfg, timeout_ms, chain_context=None):
    findings = []
    for op in [o for o in operations if o["method"] == "GET"]:
        base = build_happy_path_request(op, chain_context)
        label = f"{op['method']} {op['path']}"
        first = http_request(base_url=base_url, path=op["path"], method=op["method"],
                              path_params=base["pathParams"], query_params=base["queryParams"],
                              headers=base["headers"], auth_cfg=auth_cfg, timeout_ms=timeout_ms)
        if not first["ok"]:
            continue
        h = {k.lower(): v for k, v in (first.get("headers") or {}).items()}
        cache_control = h.get("cache-control")
        etag = h.get("etag")
        last_modified = h.get("last-modified")
        first_snapshot = build_snapshot(first, {"request": {"valueSources": base["valueSources"]}})

        if not cache_control and not etag and not last_modified:
            findings.append({
                "category": "cache", "severity": "low", "endpoint": label,
                "title": "No cache-related headers present",
                "detail": "No Cache-Control, ETag, or Last-Modified header returned. Clients/CDNs cannot make "
                          "informed caching decisions.", **first_snapshot,
            })
            continue

        if cache_control and re.search(r"no-store", cache_control, re.I):
            findings.append({"category": "cache", "severity": "info", "endpoint": label,
                              "title": "Response explicitly marked non-cacheable",
                              "detail": f"Cache-Control: {cache_control}", "pass": True, **first_snapshot})
        elif cache_control and not re.search(r"private", cache_control, re.I) and auth_cfg:
            findings.append({
                "category": "cache", "severity": "medium", "endpoint": label,
                "title": "Authenticated response may be publicly cacheable",
                "detail": f"Cache-Control: {cache_control}. An authenticated/personalized endpoint should "
                          "typically use 'private' or 'no-store' to avoid shared-cache leakage.", **first_snapshot,
            })

        if etag:
            conditional = http_request(base_url=base_url, path=op["path"], method=op["method"],
                                        path_params=base["pathParams"], query_params=base["queryParams"],
                                        headers={**base["headers"], "If-None-Match": etag}, auth_cfg=auth_cfg, timeout_ms=timeout_ms)
            cond_extra = {"request": {"valueSources": {**base["valueSources"], "header.If-None-Match": f"set to ETag from prior response ({etag})"}}}
            if conditional["ok"] and conditional["status"] == 304:
                findings.append({"category": "cache", "severity": "info", "endpoint": label,
                                  "title": "Conditional GET (ETag) supported",
                                  "detail": "If-None-Match returned 304 Not Modified as expected.", "pass": True,
                                  **build_snapshot(conditional, cond_extra)})
            elif conditional["ok"]:
                findings.append({"category": "cache", "severity": "low", "endpoint": label,
                                  "title": "ETag present but conditional GET not honored",
                                  "detail": f"Expected 304 with matching If-None-Match, got HTTP {conditional['status']}.",
                                  **build_snapshot(conditional, cond_extra)})
    return findings


def run_sustained_load_test(base_url, operations, auth_cfg, timeout_ms, chain_context=None, batches=5, requests_per_batch=10):
    """IMPORTANT LIMITATION: true memory-leak detection requires server-side process metrics that
    a black-box HTTP client cannot observe. This instead tracks whether median response time
    trends upward across sequential batches under constant load - a common *symptom* of
    server-side leaks (connection pool exhaustion, unbounded caches, growing memory), not proof.
    Confirm suspected leaks with server-side profiling while re-running this same load."""
    findings = []
    op = next((o for o in operations if o["method"] == "GET"), operations[0] if operations else None)
    if not op:
        return findings
    base = build_happy_path_request(op, chain_context)
    label = f"{op['method']} {op['path']}"
    batch_medians = []
    error_count = 0
    sample_result = None

    for _ in range(batches):
        with concurrent.futures.ThreadPoolExecutor(max_workers=requests_per_batch) as pool:
            futures = [pool.submit(http_request, base_url=base_url, path=op["path"], method=op["method"],
                                    path_params=base["pathParams"], query_params=base["queryParams"],
                                    headers=base["headers"], auth_cfg=auth_cfg, timeout_ms=timeout_ms)
                       for _ in range(requests_per_batch)]
            times = []
            for f in concurrent.futures.as_completed(futures):
                r = f.result()
                if r["ok"]:
                    times.append(r["timeMs"])
                else:
                    error_count += 1
                if sample_result is None:
                    sample_result = r
        times.sort()
        batch_medians.append(times[len(times) // 2] if times else None)

    valid_medians = [m for m in batch_medians if m is not None]
    half = max(1, -(-len(valid_medians) // 2))
    first_half, second_half = valid_medians[:half], valid_medians[half:]
    avg = lambda arr: (sum(arr) / len(arr)) if arr else 0
    first_avg, second_avg = avg(first_half), avg(second_half)
    drift_pct = ((second_avg - first_avg) / first_avg * 100) if first_avg > 0 else 0

    sample_snapshot = build_snapshot(sample_result, {"request": {"valueSources": base["valueSources"]}}) if sample_result else {}

    if drift_pct > 40:
        findings.append({
            "category": "performance-sustained-load", "severity": "medium", "endpoint": label,
            "title": "Latency drift detected under sustained load (possible resource leak symptom)",
            "detail": f"Median latency rose {drift_pct:.1f}% from the first half ({first_avg:.0f}ms) to the "
                      f"second half ({second_avg:.0f}ms) of a {batches * requests_per_batch}-request run. This can "
                      "indicate connection/memory leaks, unbounded caching, or thread-pool exhaustion server-side. "
                      "Confirm with server-side profiling (heap snapshots / APM) - this HTTP-only test cannot see "
                      "server memory directly.", **sample_snapshot,
        })
    else:
        findings.append({
            "category": "performance-sustained-load", "severity": "info", "endpoint": label,
            "title": "No significant latency drift under sustained load",
            "detail": f"Batch medians (ms): {', '.join('n/a' if m is None else f'{m:.0f}' for m in batch_medians)}. "
                      f"Errors: {error_count}/{batches * requests_per_batch}.", "pass": True, **sample_snapshot,
        })

    if error_count > 0:
        findings.append({
            "category": "performance-sustained-load", "severity": "high" if error_count > requests_per_batch else "low",
            "endpoint": label, "title": "Errors/timeouts occurred during sustained load",
            "detail": f"{error_count} of {batches * requests_per_batch} requests failed or timed out.", **sample_snapshot,
        })
    return findings


# ---------------------------------------------------------------------------------------------
# Discovery mode (ported from discovery.js) - used when there's a base URL but no spec. Both
# phases are READ-ONLY (GET only) - this never creates, updates, or deletes anything.
# ---------------------------------------------------------------------------------------------

SPEC_PATHS = [
    "/openapi.json", "/openapi.yaml", "/openapi.yml",
    "/swagger.json", "/swagger.yaml",
    "/v1/openapi.json", "/v2/openapi.json", "/v3/openapi.json",
    "/v1/swagger.json", "/v2/swagger.json", "/v3/api-docs",
    "/api-docs", "/api-docs.json", "/api/openapi.json", "/api/swagger.json",
    "/docs/openapi.json", "/.well-known/openapi.json",
    "/swagger-ui/swagger.json", "/swagger-ui.json",
]

DEFAULT_RESOURCE_WORDS = [
    "users", "user", "accounts", "account", "items", "item", "products", "product",
    "orders", "order", "posts", "post", "comments", "comment", "categories", "category",
    "customers", "customer", "auth", "login", "health", "status", "ping", "version",
    "me", "profile", "tasks", "task", "projects", "project", "payments", "payment",
    "invoices", "invoice", "reviews", "review", "tags", "tag", "files", "file",
    "notifications", "notification", "messages", "message", "sessions", "session",
]

DISCOVERY_PREFIXES = ["", "/api", "/api/v1", "/v1", "/api/v2", "/v2"]


def _try_parse_spec(raw_body):
    if not raw_body:
        return None
    try:
        obj = json.loads(raw_body)
        if isinstance(obj, dict) and (obj.get("openapi") or obj.get("swagger")):
            return obj
    except Exception:
        pass
    try:
        obj = yaml.safe_load(raw_body)
        if isinstance(obj, dict) and (obj.get("openapi") or obj.get("swagger")):
            return obj
    except Exception:
        pass
    return None


def _extract_sample_id(body):
    lst = body if isinstance(body, list) else (body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), list) else None)
    if lst and isinstance(lst[0], dict) and lst[0].get("id") is not None:
        return lst[0]["id"]
    return None


def _infer_schema(value, depth=0):
    if depth > 4 or value is None:
        return {}
    if isinstance(value, list):
        return {"type": "array", "items": _infer_schema(value[0], depth + 1) if value else {}}
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, str):
        return {"type": "string"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    if isinstance(value, dict):
        return {"type": "object", "properties": {k: _infer_schema(v, depth + 1) for k, v in value.items()}}
    return {}


def _build_openapi_from_discovery(base_url, discovered):
    paths = {}
    for entry in discovered:
        path, method, body = entry["path"], entry["method"], entry["body"]
        schema = None
        if isinstance(body, (dict, list)):
            sample = body[0] if isinstance(body, list) and body else (body if isinstance(body, dict) else {})
            inferred = _infer_schema(sample)
            schema = {"type": "array", "items": inferred} if isinstance(body, list) else inferred

        parameters = []
        if "{id}" in path:
            parameters.append({"name": "id", "in": "path", "required": True, "schema": {"type": "string"}})

        paths.setdefault(path, {})[method.lower()] = {
            "operationId": f"{method.lower()}_{re.sub(r'[/{}]', '_', path)}",
            "parameters": parameters,
            "responses": {"200": {"description": "Auto-generated from one live sample response - not a documented contract.",
                                   "content": {"application/json": {"schema": schema}} if schema else None}},
        }
    return {
        "openapi": "3.0.0",
        "info": {"title": "Auto-discovered API (undocumented)", "version": "0.0.0-discovered",
                  "description": "Generated automatically by probing common endpoint patterns and inferring "
                                  "schemas from real GET responses. Best-effort approximation, not authoritative "
                                  "documentation - review before relying on it, and expect it to miss write "
                                  "endpoints (POST/PUT/PATCH/DELETE) and any resource whose name wasn't guessed."},
        "servers": [{"url": base_url}],
        "paths": paths,
    }


def discover_spec(base_url, auth_cfg, timeout_ms, resource_hints=None):
    resource_hints = resource_hints or []
    for spec_path in SPEC_PATHS:
        res = http_request(base_url=base_url, path=spec_path, method="GET", auth_cfg=auth_cfg, timeout_ms=timeout_ms)
        if res["ok"] and res["status"] == 200:
            parsed = _try_parse_spec(res.get("rawBody"))
            if parsed:
                return {"source": "published-spec", "path": spec_path, "spec": parsed, "discovered": []}

    words = list(dict.fromkeys([*DEFAULT_RESOURCE_WORDS, *resource_hints]))
    seen_paths = set()
    discovered = []

    for prefix in DISCOVERY_PREFIXES:
        for word in words:
            path = f"{prefix}/{word}"
            if path in seen_paths:
                continue
            seen_paths.add(path)
            res = http_request(base_url=base_url, path=path, method="GET", auth_cfg=auth_cfg, timeout_ms=timeout_ms)
            if not res["ok"] or res["status"] is None or res["status"] < 200 or res["status"] >= 300:
                continue
            discovered.append({"path": path, "method": "GET", "body": res.get("body") or res.get("rawBody")})

            sample_id = _extract_sample_id(res.get("body"))
            if sample_id is not None:
                detail_path = f"{path}/{sample_id}"
                detail_res = http_request(base_url=base_url, path=detail_path, method="GET", auth_cfg=auth_cfg, timeout_ms=timeout_ms)
                if detail_res["ok"] and detail_res["status"] is not None and 200 <= detail_res["status"] < 300:
                    templated_path = f"{path}/{{id}}"
                    if templated_path not in seen_paths:
                        seen_paths.add(templated_path)
                        discovered.append({"path": templated_path, "method": "GET", "body": detail_res.get("body") or detail_res.get("rawBody")})

    if not discovered:
        return {"source": "none", "spec": None, "discovered": []}
    return {"source": "discovered", "spec": _build_openapi_from_discovery(base_url, discovered), "discovered": discovered}


# ---------------------------------------------------------------------------------------------
# Optional AI layer - reuses Scout's own BYOK provider/key (Settings page), not a separate key
# ---------------------------------------------------------------------------------------------

def is_ai_enabled():
    return bool(st.session_state.get("byok_api_key"))


def _ask_ai(prompt, max_tokens=1500):
    if not is_ai_enabled():
        return None
    provider = st.session_state.get("byok_provider")
    api_key = st.session_state.get("byok_api_key")
    model = st.session_state.get("byok_model")
    try:
        return call_model_text(provider, api_key, model, "You are an expert API security tester.",
                                [{"type": "text", "text": prompt}], max_tokens=max_tokens)
    except Exception as e:
        return f"[AI call failed: {e}]"


def generate_additional_test_ideas(operations):
    if not is_ai_enabled():
        return None
    ops_summary = "\n".join(
        f"{o['method']} {o['path']} — params: " + (", ".join(p.get("name", "") for p in o.get("parameters") or []) or "none")
        for o in operations[:40]
    )
    prompt = (
        "Given this list of API operations, suggest 8-12 additional, high-value test cases that go beyond "
        "generic schema/negative/OWASP checks - focus on business-logic abuse, state machine violations (e.g. "
        "skipping workflow steps), race conditions, and domain-specific edge cases you can infer from the naming.\n\n"
        f"Operations:\n{ops_summary}\n\n"
        "Respond as a concise bullet list. Each bullet: one test idea + why it matters. No preamble."
    )
    return _ask_ai(prompt)


def analyze_responses_for_anomalies(samples):
    if not is_ai_enabled():
        return None
    trimmed = [{"endpoint": s["endpoint"], "status": s["status"],
                "body": (s["body"] if isinstance(s["body"], str) else json.dumps(s["body"]))[:500]}
               for s in samples[:15]]
    prompt = (
        "You are reviewing real API responses captured during automated testing. Look for anomalies that simple "
        "schema checks would miss: inconsistent data types for the same field across endpoints, suspicious/"
        "placeholder data, information leakage (internal IDs, stack traces, file paths), inconsistent pagination/"
        f"error shapes, or anything that looks like a bug.\n\nResponses (JSON array):\n{json.dumps(trimmed, indent=2)}\n\n"
        'Respond as a concise bullet list of concrete anomalies found (skip generic advice). If nothing notable, '
        'say "No anomalies detected."'
    )
    return _ask_ai(prompt, max_tokens=1200)


def generate_report_narrative(summary, top_findings):
    if not is_ai_enabled():
        return None
    findings_text = "\n".join(
        f"{i+1}. [{f['severity']}] {f['title']} — {f['endpoint']}: {f['detail']}" for i, f in enumerate(top_findings)
    )
    prompt = (
        "Write a concise (150-250 word) executive summary of an API test run for a technical audience. Be direct "
        f"and specific, not generic.\n\nSummary stats: {json.dumps(summary)}\n\nTop findings (highest severity "
        f"first):\n{findings_text}\n\nFocus on: overall risk posture, the 2-3 most urgent issues to fix first, and "
        "one sentence on residual testing coverage the user should still do manually (e.g. authenticated "
        "multi-tenant BOLA testing with two real accounts, and server-side memory profiling for leak confirmation)."
    )
    return _ask_ai(prompt, max_tokens=600)


# ---------------------------------------------------------------------------------------------
# Report generation (ported from reportGenerator.js) - HTML/Markdown/CSV/JSON, all built in
# memory and offered as download buttons (consistent with Scout's other testing modules).
# ---------------------------------------------------------------------------------------------

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}


def summarize_findings(findings):
    summary = {"total": len(findings), "byCategory": {}, "bySeverity": {"high": 0, "medium": 0, "low": 0, "info": 0}}
    for f in findings:
        summary["byCategory"][f["category"]] = summary["byCategory"].get(f["category"], 0) + 1
        summary["bySeverity"][f["severity"]] = summary["bySeverity"].get(f["severity"], 0) + 1
    return summary


def _escape_html(s):
    return (str(s if s is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


def _safe_stringify(value):
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value)
    except Exception:
        return str(value)


def render_markdown_report(base_url, timestamp, summary, sorted_findings, narrative, ai_ideas, ai_anomalies):
    lines = ["# API Test Report", "", f"**Target:** {base_url}", f"**Run at:** {timestamp}", "",
             "## Summary", "", f"Total checks recorded: {summary['total']}", "",
             "| Severity | Count |", "|---|---|"]
    for sev in ["high", "medium", "low", "info"]:
        lines.append(f"| {sev} | {summary['bySeverity'].get(sev, 0)} |")
    lines.append("")

    if narrative:
        lines += ["## AI Executive Summary", "", narrative, ""]

    lines += ["## Findings", ""]
    failing = [f for f in sorted_findings if not f.get("pass")]
    passing = [f for f in sorted_findings if f.get("pass")]

    def esc_cell(t):
        return str(t or "").replace("|", "\\|").replace("\n", " ")

    if not failing:
        lines.append("No issues flagged.")
    else:
        lines += ["| Severity | Category | Endpoint | Title | Detail |", "|---|---|---|---|---|"]
        for f in failing:
            lines.append(f"| {f['severity']} | {f['category']} | {f['endpoint']} | {f['title']} | {esc_cell(f['detail'])} |")
    lines += ["", f"<details><summary>{len(passing)} passing / informational checks</summary>", "",
              "| Category | Endpoint | Title | Detail |", "|---|---|---|---|"]
    for f in passing:
        lines.append(f"| {f['category']} | {f['endpoint']} | {f['title']} | {esc_cell(f['detail'])} |")
    lines += ["", "</details>", ""]

    if ai_ideas:
        lines += ["## AI-Suggested Additional Test Ideas", "", ai_ideas, ""]
    if ai_anomalies:
        lines += ["## AI Response Anomaly Scan", "", ai_anomalies, ""]

    lines += ["## Known Limitations", "",
              "- BOLA (broken object-level authorization) checks here are single-account heuristics; full "
              "verification requires testing with two distinct authenticated users and comparing access.\n"
              "- Memory-leak testing is inferred from response-latency drift under sustained load, not direct "
              "memory measurement. Confirm suspected leaks with server-side profiling.\n"
              "- SSRF and insufficient-logging checks are black-box heuristics; SSRF confirmation ideally uses an "
              "out-of-band listener, and logging/monitoring coverage requires server-side log review.\n"
              "- AI-generated content (executive summary, extra test ideas, anomaly scan) is a second opinion, "
              "not a guarantee - verify before acting on it.\n"
              "- Report files (JSON/CSV/HTML) may embed full request headers, including any Authorization token "
              "or API key you supplied for the run. Treat report files as sensitive and don't share them carelessly.",
              ""]
    return "\n".join(lines)


CSV_COLUMNS = ["severity", "category", "endpoint", "title", "detail", "pass",
               "request_method", "request_url", "request_headers", "request_body",
               "response_status", "response_status_text", "response_headers", "response_body"]


def render_csv_report(findings):
    buf = io.StringIO()
    writer = csv_module.writer(buf)
    writer.writerow(CSV_COLUMNS)
    for f in findings:
        req = f.get("request") or {}
        res = f.get("response") or {}
        writer.writerow([
            f["severity"], f["category"], f["endpoint"], f["title"], f["detail"], "true" if f.get("pass") else "false",
            req.get("method"), req.get("url"),
            json.dumps(req.get("headers")) if req.get("headers") else "",
            _safe_stringify(req.get("body")) if req.get("body") is not None else "",
            res.get("status"), res.get("statusText"),
            json.dumps(res.get("headers")) if res.get("headers") else "",
            _safe_stringify(res.get("body")) if res.get("body") is not None else "",
        ])
    return buf.getvalue()


def _render_finding_row_html(f):
    pill_class = "pass" if f.get("pass") else f["severity"]
    pill_text = "pass" if f.get("pass") else f["severity"]
    status_code = f.get("response", {}).get("status", "—") if f.get("response") else "—"
    parts = []
    req, resp = f.get("request"), f.get("response")
    if req:
        dyn = req.get("valueSources")
        dyn_text = f"\n\nDynamic values used (chained vs. generated):\n{json.dumps(dyn, indent=2)}" if dyn else ""
        req_text = (f"{req.get('method')} {req.get('url')}\n\n"
                    f"Headers:\n{json.dumps(req.get('headers') or {}, indent=2)}\n\n"
                    f"Body:\n{_safe_stringify(req.get('body') if req.get('body') is not None else '(none)')}"
                    f"{dyn_text}")
        parts.append(f"<div class='block'><h4>Request</h4><pre>{_escape_html(req_text)}</pre></div>")
    if resp:
        resp_text = (f"{resp.get('status') or ''} {resp.get('statusText') or ''}\n\n"
                     f"Headers:\n{json.dumps(resp.get('headers') or {}, indent=2)}\n\n"
                     f"Body:\n{_safe_stringify(resp.get('body') if resp.get('body') is not None else '(none)')}")
        parts.append(f"<div class='block'><h4>Response</h4><pre>{_escape_html(resp_text)}</pre></div>")
    if not parts:
        parts.append("<p class='muted'>No request/response snapshot recorded for this check.</p>")
    return f"""<details class="finding">
    <summary>
      <span class="pill {pill_class}">{_escape_html(pill_text)}</span>
      <span class="cat">{_escape_html(f['category'])}</span>
      <span class="endpoint">{_escape_html(f['endpoint'])}</span>
      <span class="status-code">{_escape_html(status_code)}</span>
      <span class="title">{_escape_html(f['title'])}</span>
    </summary>
    <div class="finding-body">
      <p>{_escape_html(f.get('detail', ''))}</p>
      {''.join(parts)}
    </div>
  </details>"""


REPORT_HTML_STYLE = """
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #0f1115; color: #e6e8ec; margin: 0; padding: 32px; }
  h1 { font-size: 20px; margin-bottom: 4px; }
  .meta { color: #9aa2b1; font-size: 13px; margin-bottom: 20px; }
  h2 { font-size: 16px; margin-top: 32px; border-bottom: 1px solid #2b303b; padding-bottom: 6px; }
  .badges { display: flex; gap: 12px; margin: 12px 0; }
  .badge { background: #1e222b; border: 1px solid #2b303b; border-radius: 6px; padding: 10px 16px; min-width: 80px; text-align: center; }
  .badge b { display: block; font-size: 20px; }
  .badge.high b { color: #ff5c5c; } .badge.medium b { color: #ffa94d; } .badge.low b { color: #ffd93d; } .badge.info b { color: #7d8794; }
  .narrative { background: #1e222b; border-left: 3px solid #5b9dff; border-radius: 6px; padding: 14px 16px; white-space: pre-wrap; font-size: 13px; }
  details.finding { background: #171a21; border: 1px solid #2b303b; border-radius: 6px; margin-bottom: 6px; }
  details.finding summary { cursor: pointer; padding: 10px 12px; display: flex; gap: 10px; align-items: baseline; list-style: none; }
  details.finding summary::-webkit-details-marker { display: none; }
  .pill { font-size: 11px; font-weight: 700; text-transform: uppercase; padding: 2px 8px; border-radius: 10px; flex-shrink: 0; }
  .pill.high { background: rgba(255,92,92,0.15); color: #ff5c5c; }
  .pill.medium { background: rgba(255,169,77,0.15); color: #ffa94d; }
  .pill.low { background: rgba(255,217,61,0.15); color: #ffd93d; }
  .pill.info { background: rgba(125,135,148,0.15); color: #7d8794; }
  .pill.pass { background: rgba(92,214,140,0.15); color: #5cd68c; }
  .cat { color: #9aa2b1; font-size: 12px; flex-shrink: 0; }
  .endpoint { font-family: monospace; font-size: 12px; color: #5b9dff; flex-shrink: 0; }
  .status-code { font-family: monospace; font-size: 12px; font-weight: 700; color: #e6e8ec; flex-shrink: 0; min-width: 30px; }
  .title { font-size: 13px; }
  .finding-body { padding: 4px 16px 14px; font-size: 13px; }
  .block { margin-top: 10px; }
  .block h4 { margin: 0 0 4px; font-size: 12px; color: #9aa2b1; text-transform: uppercase; }
  pre { background: #0a0c10; border: 1px solid #2b303b; border-radius: 6px; padding: 10px; overflow-x: auto; font-size: 12px; white-space: pre-wrap; word-break: break-word; }
  .muted { color: #6b7280; font-size: 12px; }
  .footer { margin-top: 40px; font-size: 12px; color: #6b7280; }
"""


def render_html_report(base_url, timestamp, summary, sorted_findings, narrative, ai_ideas, ai_anomalies):
    failing = [f for f in sorted_findings if not f.get("pass")]
    passing = [f for f in sorted_findings if f.get("pass")]
    badges = "".join(
        f'<div class="badge {sev}"><b>{summary["bySeverity"].get(sev, 0)}</b>{sev}</div>'
        for sev in ["high", "medium", "low", "info"]
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>API Test Report — {_escape_html(base_url)}</title>
<style>{REPORT_HTML_STYLE}</style>
</head>
<body>
  <h1>API Test Report</h1>
  <div class="meta">Target: {_escape_html(base_url)} &middot; Run at: {_escape_html(timestamp)}</div>
  <div class="badges">{badges}</div>
  {f'<h2>AI Executive Summary</h2><div class="narrative">{_escape_html(narrative)}</div>' if narrative else ''}
  <h2>Findings ({len(failing)} flagged)</h2>
  {''.join(_render_finding_row_html(f) for f in failing) if failing else '<p>No issues flagged.</p>'}
  <h2>Passing / informational checks ({len(passing)})</h2>
  {''.join(_render_finding_row_html(f) for f in passing)}
  {f'<h2>AI-Suggested Additional Test Ideas</h2><div class="narrative">{_escape_html(ai_ideas)}</div>' if ai_ideas else ''}
  {f'<h2>AI Response Anomaly Scan</h2><div class="narrative">{_escape_html(ai_anomalies)}</div>' if ai_anomalies else ''}
  <div class="footer">
    Click any row above to expand full request/response detail (where captured). Report files may contain
    credentials you supplied for the run (Authorization headers, API keys) - handle them as sensitive.
  </div>
</body>
</html>
"""


def build_report_bundle(base_url, findings, ai_ideas, ai_anomalies, ai_narrative):
    summary = summarize_findings(findings)
    sorted_findings = sorted(findings, key=lambda f: SEVERITY_ORDER.get(f["severity"], 9))
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    json_report = {"baseUrl": base_url, "timestamp": timestamp, "summary": summary,
                    "findings": sorted_findings, "aiNarrative": ai_narrative, "aiTestIdeas": ai_ideas,
                    "aiAnomalies": ai_anomalies}
    return {
        "summary": summary,
        "sortedFindings": sorted_findings,
        "json": json.dumps(json_report, indent=2, default=str),
        "md": render_markdown_report(base_url, timestamp, summary, sorted_findings, ai_narrative, ai_ideas, ai_anomalies),
        "csv": render_csv_report(sorted_findings),
        "html": render_html_report(base_url, timestamp, summary, sorted_findings, ai_narrative, ai_ideas, ai_anomalies),
    }


# ---------------------------------------------------------------------------------------------
# Orchestration - shared by the background job, mirrors runner.js's resolveOperations/runPipeline
# ---------------------------------------------------------------------------------------------

def resolve_operations(job, url, spec_text=None, spec_url=None, discover=False, resource_hints=None,
                        auth_cfg=None, timeout_ms=REQUEST_TIMEOUT_MS_DEFAULT):
    resource_hints = resource_hints or []
    operations, base_url, discovered_spec = [], url, None
    try:
        if spec_text:
            spec = parse_spec_text(spec_text)
            operations = normalize_operations(spec)
            base_url = resolve_base_url(url, infer_base_url(spec))
            job["messages"].append(("info", f"Loaded uploaded/pasted spec — {len(operations)} operation(s)."))
            job["messages"].append(("info", f"Resolved base URL: {base_url}"))
        elif spec_url:
            spec = fetch_spec_from_url(spec_url, timeout_ms)
            operations = normalize_operations(spec)
            base_url = resolve_base_url(url, infer_base_url(spec))
            job["messages"].append(("info", f"Loaded spec from {spec_url} — {len(operations)} operation(s)."))
            job["messages"].append(("info", f"Resolved base URL: {base_url}"))
        elif discover:
            job["messages"].append(("info", "No spec provided — running discovery (GET-only, read-only)..."))
            result = discover_spec(url, auth_cfg, timeout_ms, resource_hints)
            if result["source"] == "none":
                job["messages"].append(("error", "No spec found at common paths, and no endpoints responded to "
                                                   "common resource-name probing. Try adding resource hints, or "
                                                   "provide a spec."))
                return {"error": "discovery-failed", "operations": [], "baseUrl": url, "discoveredSpec": None}
            operations = normalize_operations(result["spec"])
            if result["source"] == "published-spec":
                base_url = resolve_base_url(url, infer_base_url(result["spec"]))
            discovered_spec = result["spec"]
            if result["source"] == "published-spec":
                job["messages"].append(("info", f"Found an existing spec published at {result['path']} — using it directly."))
            else:
                job["messages"].append(("info", f"No published spec found. Discovered {len(operations)} "
                                                  "operation(s) by probing common endpoint names. Schemas were "
                                                  "inferred from a single live sample each - contract checks "
                                                  "against them will trivially \"pass\"."))
        else:
            operations = [{"path": "/", "method": "GET", "operationId": "root", "parameters": [],
                            "requestBodySchema": None, "responses": {}, "security": [], "tags": []}]
            job["messages"].append(("info", "No spec/discovery provided — probing a minimal default operation set (GET /)."))
    except Exception as e:
        job["messages"].append(("error", f"Failed to load spec: {e}"))
        return {"error": "spec-load-failed", "operations": [], "baseUrl": base_url, "discoveredSpec": None}

    return {"operations": operations, "baseUrl": base_url, "discoveredSpec": discovered_spec}


def run_pipeline(job, url, spec_text=None, spec_url=None, discover=False, resource_hints=None,
                  auth_cfg=None, timeout_ms=REQUEST_TIMEOUT_MS_DEFAULT, skip=None, rate_limit_burst_size=25,
                  enable_chaining=True, enable_ai=True):
    """Runs the full pipeline; `job` is the bg_jobs job dict this updates (progress/note/messages/
    result) so the UI can show live progress while this executes on a background thread."""
    skip = set(skip or [])
    all_steps = ["chaining", "contract", "negative", "security", "rateLimit", "cache", "load", "ai", "report"]
    total_steps = len(all_steps)

    def advance(i, note):
        job["progress"] = min(0.98, i / total_steps)
        job["note"] = note

    resolved = resolve_operations(job, url, spec_text, spec_url, discover, resource_hints, auth_cfg, timeout_ms)
    if resolved.get("error"):
        job["result"] = {"error": resolved["error"]}
        return

    operations, base_url = resolved["operations"], resolved["baseUrl"]
    if not operations:
        job["messages"].append(("error", "No operations to test."))
        job["result"] = {"error": "no-operations"}
        return
    if not base_url:
        job["messages"].append(("error", "No base URL to test against."))
        job["result"] = {"error": "no-base-url"}
        return

    all_findings = []
    step_i = 0

    chain_context = {}
    if enable_chaining and "chaining" not in skip:
        advance(step_i, "Running API chaining (creating seed resources)...")
        chain_context, chain_log = resolve_chain(base_url, operations, auth_cfg, timeout_ms)
        all_findings += chain_findings_from_log(chain_log)
    step_i += 1

    step_fns = [
        ("contract", "Running contract tests...", lambda: run_contract_tests(base_url, operations, auth_cfg, timeout_ms, chain_context)),
        ("negative", "Running negative tests...", lambda: run_negative_tests(base_url, operations, auth_cfg, timeout_ms, chain_context)),
        ("security", "Running OWASP API security checks...", lambda: run_security_tests(base_url, operations, auth_cfg, timeout_ms, chain_context)),
        ("rateLimit", "Running rate-limit test...", lambda: run_rate_limit_test(base_url, operations, auth_cfg, timeout_ms, rate_limit_burst_size, chain_context)),
        ("cache", "Running cache behavior tests...", lambda: run_cache_tests(base_url, operations, auth_cfg, timeout_ms, chain_context)),
        ("load", "Running sustained-load latency test...", lambda: run_sustained_load_test(base_url, operations, auth_cfg, timeout_ms, chain_context)),
    ]
    for name, note, fn in step_fns:
        step_i += 1
        if name in skip:
            continue
        advance(step_i, note)
        all_findings += fn()

    step_i += 1
    ai_ideas = ai_anomalies = ai_narrative = None
    if enable_ai and is_ai_enabled():
        advance(step_i, "Running AI layer (extra test ideas + anomaly scan)...")
        ai_ideas = generate_additional_test_ideas(operations)
        samples = []
        for op in operations[:15]:
            built = build_happy_path_request(op, chain_context)
            res = http_request(base_url=base_url, path=op["path"], method=op["method"],
                                path_params=built["pathParams"], query_params=built["queryParams"],
                                headers=built["headers"], body=built["body"], auth_cfg=auth_cfg, timeout_ms=timeout_ms)
            if res["ok"]:
                samples.append({"endpoint": f"{op['method']} {op['path']}", "status": res["status"],
                                 "body": res.get("body") if res.get("body") is not None else res.get("rawBody")})
        ai_anomalies = analyze_responses_for_anomalies(samples)

    step_i += 1
    advance(step_i, "Building report...")
    summary_preview = summarize_findings(all_findings)
    top_findings = sorted([f for f in all_findings if not f.get("pass")],
                          key=lambda f: SEVERITY_ORDER.get(f["severity"], 9))[:10]
    if enable_ai and is_ai_enabled():
        ai_narrative = generate_report_narrative(summary_preview, top_findings)

    report = build_report_bundle(base_url, all_findings, ai_ideas, ai_anomalies, ai_narrative)

    job["progress"] = 1.0
    job["note"] = "Done."
    job["result"] = {
        "baseUrl": base_url, "operationsCount": len(operations), "discoveredSpec": resolved.get("discoveredSpec"),
        "findings": all_findings, "report": report,
    }


def _run_api_test_job(job, auth_email, **kwargs):
    """Background-thread worker for the Run tests button (see bg_jobs.py)."""
    try:
        run_pipeline(job, **kwargs)
        result = job.get("result") or {}
        if not result.get("error"):
            auth.log_usage(auth_email, "api_testing_run", kwargs.get("url", ""))
            auth.log_event(auth_email, "api_testing_run", kwargs.get("url", ""), "")
    except Exception as e:
        job["messages"].append(("error", f"Run failed unexpectedly: {e}"))
        job["result"] = {"error": str(e)}
    job["progress"] = 1.0
    job["note"] = "Done."


# ---------------------------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------------------------

SEVERITY_BADGE = {"high": "\U0001F534", "medium": "\U0001F7E0", "low": "\U0001F7E1", "info": "⚪"}


def _normalize_target_url(raw):
    raw = (raw or "").strip()
    if not raw:
        return None
    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = "https://" + raw
    parsed = urlparse(raw)
    if not parsed.netloc:
        return None
    return raw.rstrip("/")


def render_api_testing_page():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F50C API Testing</div>', unsafe_allow_html=True)
    st.caption(
        "AI-assisted, black-box REST API testing. Point Scout at a base URL - with an OpenAPI/Swagger spec if "
        "you have one - and it runs contract/negative testing, OWASP API Security Top 10 heuristic checks, "
        "rate-limit, cache, and sustained-load tests, then (if a BYOK key is set on the Settings page) asks the "
        "AI for extra business-logic test ideas, an anomaly scan, and an executive summary."
    )

    _job = bg_jobs.get("api_testing_job")
    if _job and _job["status"] == "running":
        st.info("Test run is in progress in the background - you can safely switch to other tabs; it'll keep "
                "going and the results will be waiting here when you come back.")
        st.progress(_job.get("progress", 0.0), text=_job.get("note", "Working..."))
        bg_jobs.poll_and_rerun()
        return
    elif _job and _job["status"] in ("done", "error"):
        _result, _messages, _err = bg_jobs.finish("api_testing_job")
        if _err:
            st.error(f"Run failed unexpectedly: {_err}")
        elif _result:
            if _result.get("error"):
                st.session_state["api_testing_result"] = None
            else:
                st.session_state["api_testing_result"] = _result
        bg_jobs.replay_messages(_messages)

    with st.container(key="api_testing_target"):
        st.markdown("**a. Target**")
        persist_widget("apitest_url", "")
        target_url = st.text_input("Base URL to test", placeholder="https://api.example.com", key="apitest_url",
                                    help="Every request during the run is sent relative to this URL.")
        save_widget("apitest_url")

        persist_widget("apitest_spec_mode", "No spec (probe GET / only)")
        spec_mode = st.radio(
            "OpenAPI/Swagger spec source",
            ["No spec (probe GET / only)", "Auto-discover (read-only)", "Spec URL", "Upload spec file", "Paste spec text"],
            key="apitest_spec_mode", horizontal=True,
        )
        save_widget("apitest_spec_mode")

        spec_text, spec_url, resource_hints = None, None, []
        if spec_mode == "Spec URL":
            persist_widget("apitest_spec_url", "")
            spec_url = st.text_input("Spec URL (JSON or YAML)", placeholder="https://api.example.com/openapi.json",
                                      key="apitest_spec_url")
            save_widget("apitest_spec_url")
        elif spec_mode == "Upload spec file":
            uploaded = st.file_uploader("Upload OpenAPI/Swagger spec (.json/.yaml/.yml)", type=["json", "yaml", "yml"],
                                         key="apitest_spec_upload")
            if uploaded is not None:
                spec_text = uploaded.read().decode("utf-8", errors="ignore")
        elif spec_mode == "Paste spec text":
            persist_widget("apitest_spec_paste", "")
            spec_text = st.text_area("Paste OpenAPI/Swagger spec (JSON or YAML)", height=150, key="apitest_spec_paste")
            save_widget("apitest_spec_paste")
        elif spec_mode == "Auto-discover (read-only)":
            persist_widget("apitest_resource_hints", "")
            hints_raw = st.text_input("Extra resource-name hints (comma-separated, optional)",
                                       placeholder="widgets, gizmos, accounts", key="apitest_resource_hints",
                                       help="Discovery probes common resource names (users, items, orders, ...) "
                                            "across common path prefixes. Add hints here if your API's resources "
                                            "aren't common English nouns.")
            save_widget("apitest_resource_hints")
            resource_hints = [h.strip() for h in hints_raw.split(",") if h.strip()]
            st.caption("Discovery is read-only (GET requests only) - it checks common spec paths first, then "
                       "probes common resource names if none is found.")

    with st.container(key="api_testing_auth"):
        st.markdown("**b. Authentication (optional)**")
        persist_widget("apitest_auth_type", "None")
        auth_type = st.radio("Auth type", ["None", "Bearer token", "API key header", "Basic auth"],
                              key="apitest_auth_type", horizontal=True)
        save_widget("apitest_auth_type")

        bearer_token = api_key_header = api_key_value = basic_user = basic_pass = None
        if auth_type == "Bearer token":
            persist_widget("apitest_bearer", "")
            bearer_token = st.text_input("Bearer token", type="password", key="apitest_bearer")
            save_widget("apitest_bearer")
        elif auth_type == "API key header":
            c1, c2 = st.columns(2)
            with c1:
                persist_widget("apitest_apikey_header", "X-API-Key")
                api_key_header = st.text_input("Header name", key="apitest_apikey_header")
                save_widget("apitest_apikey_header")
            with c2:
                persist_widget("apitest_apikey_value", "")
                api_key_value = st.text_input("Header value", type="password", key="apitest_apikey_value")
                save_widget("apitest_apikey_value")
        elif auth_type == "Basic auth":
            c1, c2 = st.columns(2)
            with c1:
                persist_widget("apitest_basic_user", "")
                basic_user = st.text_input("Username", key="apitest_basic_user")
                save_widget("apitest_basic_user")
            with c2:
                persist_widget("apitest_basic_pass", "")
                basic_pass = st.text_input("Password", type="password", key="apitest_basic_pass")
                save_widget("apitest_basic_pass")

    with st.container(key="api_testing_settings"):
        st.markdown("**c. What to run**")
        persist_widget("apitest_categories", ["Contract", "Negative", "Security (OWASP)", "Rate limit", "Cache", "Sustained load"],
                        valid_values=["Contract", "Negative", "Security (OWASP)", "Rate limit", "Cache", "Sustained load"])
        categories = st.multiselect(
            "Test categories to run",
            ["Contract", "Negative", "Security (OWASP)", "Rate limit", "Cache", "Sustained load"],
            key="apitest_categories",
        )
        save_widget("apitest_categories")
        cat_to_skip_key = {"Contract": "contract", "Negative": "negative", "Security (OWASP)": "security",
                            "Rate limit": "rateLimit", "Cache": "cache", "Sustained load": "load"}
        skip = [key for label, key in cat_to_skip_key.items() if label not in categories]

        c1, c2 = st.columns(2)
        with c1:
            persist_widget("apitest_chaining", True)
            enable_chaining = st.checkbox(
                "Enable API chaining", key="apitest_chaining",
                help="Creates one real resource per resource group so id-based calls (GET/PUT/DELETE .../{id}) "
                     "hit something that actually exists. Creates real data on the target system - no cleanup.")
            save_widget("apitest_chaining")
        with c2:
            persist_widget("apitest_rate_burst", 25)
            rate_limit_burst_size = st.number_input("Rate-limit burst size", min_value=1, max_value=200,
                                                      key="apitest_rate_burst",
                                                      help="Concurrent requests fired during the rate-limit check.")
            save_widget("apitest_rate_burst")

        if is_ai_enabled():
            persist_widget("apitest_ai", True)
            enable_ai = st.checkbox("Include AI layer (extra test ideas, anomaly scan, executive summary) - "
                                     "uses your Settings page API key", key="apitest_ai")
            save_widget("apitest_ai")
        else:
            enable_ai = False
            st.caption("Add a BYOK API key on the Settings page to enable the optional AI layer for this run.")

    st.divider()
    persist_widget("apitest_consent", False)
    consent = st.checkbox(
        "I own this API, or I have written authorization to test it. I understand this run sends real requests - "
        "including negative, injection, and mass-assignment payloads, and burst/sustained load traffic - and that "
        "API chaining (if enabled) creates real data on the target system with no automatic cleanup.",
        key="apitest_consent",
    )
    save_widget("apitest_consent")
    if not consent:
        st.caption("This checkbox is required before a run can start - only test systems you're authorized to test, "
                   "and prefer a staging environment over production.")

    target_ready = bool(target_url and _normalize_target_url(target_url))
    run_clicked = st.button("\U0001F680 Run tests", type="primary", disabled=not (target_ready and consent))

    if run_clicked:
        normalized = _normalize_target_url(target_url)
        if not normalized:
            st.error("That doesn't look like a valid URL.")
        else:
            auth_cfg = build_auth_config(auth_type, bearer_token, api_key_header, api_key_value, basic_user, basic_pass)
            bg_jobs.start(
                "api_testing_job", _run_api_test_job, auth_email=st.session_state["auth_email"],
                url=normalized, spec_text=spec_text, spec_url=(spec_url or None),
                discover=(spec_mode == "Auto-discover (read-only)"), resource_hints=resource_hints,
                auth_cfg=auth_cfg, skip=skip, rate_limit_burst_size=int(rate_limit_burst_size),
                enable_chaining=enable_chaining, enable_ai=enable_ai,
            )
            st.rerun()

    result = st.session_state.get("api_testing_result")
    if not result:
        return

    st.divider()
    report = result["report"]
    summary = report["summary"]
    st.caption(f"Target: {result['baseUrl']} · {result['operationsCount']} operation(s) tested")
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Total checks", summary["total"])
    m2.metric(f"{SEVERITY_BADGE['high']} High", summary["bySeverity"].get("high", 0))
    m3.metric(f"{SEVERITY_BADGE['medium']} Medium", summary["bySeverity"].get("medium", 0))
    m4.metric(f"{SEVERITY_BADGE['low']} Low", summary["bySeverity"].get("low", 0))
    m5.metric(f"{SEVERITY_BADGE['info']} Info/Pass", summary["bySeverity"].get("info", 0))

    findings = report["sortedFindings"]
    df = pd.DataFrame([{
        "Severity": f["severity"], "Category": f["category"], "Endpoint": f["endpoint"],
        "Title": f["title"], "Detail": f["detail"], "Pass": bool(f.get("pass")),
    } for f in findings])

    st.markdown("**Findings**")
    fc1, fc2 = st.columns(2)
    with fc1:
        sev_filter = st.multiselect("Filter by severity", ["high", "medium", "low", "info"],
                                     default=["high", "medium"], key="apitest_sev_filter")
    with fc2:
        show_passing = st.checkbox("Include passing/informational checks", value=False, key="apitest_show_passing")

    filtered = df[df["Severity"].isin(sev_filter) if sev_filter else df["Severity"].notna()]
    if not show_passing:
        filtered = filtered[~filtered["Pass"]]
    st.dataframe(filtered, width="stretch", hide_index=True)

    if len(filtered):
        st.markdown("**Inspect one finding's full request/response**")
        idx_options = list(filtered.index)
        pick = st.selectbox(
            "Finding", idx_options,
            format_func=lambda i: f"[{findings[i]['severity']}] {findings[i]['endpoint']} — {findings[i]['title']}",
            key="apitest_pick_finding",
        )
        picked = findings[pick]
        pc1, pc2 = st.columns(2)
        with pc1:
            st.caption("Request")
            st.json(picked.get("request") or {})
        with pc2:
            st.caption("Response")
            st.json(picked.get("response") or {})

    json_report = json.loads(report["json"])
    ai_narrative = json_report.get("aiNarrative")
    ai_ideas = json_report.get("aiTestIdeas")
    ai_anomalies = json_report.get("aiAnomalies")
    if ai_narrative:
        st.markdown("**AI Executive Summary**")
        st.info(ai_narrative)
    if ai_ideas:
        with st.expander("AI-Suggested Additional Test Ideas"):
            st.markdown(ai_ideas)
    if ai_anomalies:
        with st.expander("AI Response Anomaly Scan"):
            st.markdown(ai_anomalies)

    dl1, dl2, dl3, dl4 = st.columns(4)
    with dl1:
        st.download_button("\U0001F4E5 JSON", report["json"], file_name="Scout_APITestReport.json", mime="application/json")
    with dl2:
        st.download_button("\U0001F4E5 CSV", report["csv"], file_name="Scout_APITestReport.csv", mime="text/csv")
    with dl3:
        st.download_button("\U0001F4E5 Markdown", report["md"], file_name="Scout_APITestReport.md", mime="text/markdown")
    with dl4:
        st.download_button("\U0001F4E5 HTML", report["html"], file_name="Scout_APITestReport.html", mime="text/html")

    with st.expander("Known limitations (read before trusting the output)"):
        st.markdown(
            "- **BOLA (API1)** checks are single-account heuristics - they flag \"this endpoint didn't reject an "
            "alternate ID\", which is *suspicious*, not proof. Real confirmation needs two distinct authenticated "
            "users and comparing access.\n"
            "- **\"Latency drift\" testing** is inferred from response-time trends under sustained load - a common "
            "*symptom* of server-side leaks, not a direct measurement. Confirm with server-side profiling.\n"
            "- **SSRF** checks look for the server *accepting* an internal-looking URL, not a confirmed out-of-band "
            "callback - treat flags as leads to investigate.\n"
            "- **Insufficient Logging & Monitoring (API10)** can't be assessed without server-side log access.\n"
            "- **AI-generated content** is a second opinion to help you think of things you might have missed - "
            "verify before acting on it.\n"
            "- **API chaining creates real data** on the target system and does not attempt cleanup. Disable it "
            "above if that matters, or point this at a staging/sandbox environment.\n"
            "- **Downloaded reports contain credentials** - because findings include the full request that was "
            "sent, the JSON/CSV/HTML downloads can contain any Authorization/API-key header you supplied for the "
            "run. Treat report files as sensitive."
        )
