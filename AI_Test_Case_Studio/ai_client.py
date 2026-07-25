"""Shared, provider-agnostic AI model-calling helpers for Scout (Anthropic/OpenAI/Gemini/Other
BYOK), plus the small JSON-extraction utilities used to parse model output. Split into its own
module - separate from app.py - specifically so other page modules (chaos.py, automation.py,
perf_testing.py, and any future ones) can call the model without ever doing `import app`: since
app.py is Streamlit's main script, importing it from a submodule would re-execute its entire
top-level UI code a second time in the same run and crash with duplicate-widget-key errors. Import
from here instead."""
import base64
import json

import streamlit as st

import auth

try:
    import anthropic
except ImportError:
    anthropic = None

try:
    import openai
except ImportError:
    openai = None

try:
    from google import genai
    from google.genai import types as genai_types
except ImportError:
    genai = None
    genai_types = None


def to_openai_content(blocks):
    out = []
    for b in blocks:
        if b["type"] == "text":
            out.append({"type": "text", "text": b["text"]})
        elif b["type"] == "image":
            src = b["source"]
            out.append({"type": "image_url", "image_url": {"url": f"data:{src['media_type']};base64,{src['data']}"}})
    return out


def to_gemini_content(blocks):
    parts = []
    for b in blocks:
        if b["type"] == "text":
            parts.append(genai_types.Part.from_text(text=b["text"]))
        elif b["type"] == "image":
            src = b["source"]
            parts.append(genai_types.Part.from_bytes(data=base64.b64decode(src["data"]), mime_type=src["media_type"]))
    return parts


def call_model_text(provider, api_key, model, system_prompt, content_blocks, max_tokens=8000):
    """Runs one model call, returns raw text output (no JSON parsing), and logs an estimated
    token-usage/cost record for the Billing page (never blocks on logging failures). max_tokens
    defaults to 8000 (safe across every model Scout offers) - callers generating a lot of output
    from a single call (e.g. many categories/test cases at once) should keep requests small enough
    to fit instead of raising this blindly, since some models reject a too-high value outright.

    provider is one of PROVIDERS (app.py): "Anthropic (Claude)", "OpenAI (GPT)", "Gemini (Google)",
    "Local LLM (Ollama)", or "Other (OpenAI-compatible endpoint)". For "Other" and "Local LLM", the
    base URL isn't passed as an argument (every call site across the app would need updating) -
    it's read directly from st.session_state["byok_base_url"], the same place the Settings page and
    the post-login BYOK gate screen both write it, matching how provider/api_key/model already flow
    through session_state rather than a dedicated config store."""
    if provider.startswith("Anthropic"):
        if anthropic is None:
            raise RuntimeError("The 'anthropic' package is not installed. Run: pip install anthropic")
        client = anthropic.Anthropic(api_key=api_key)
        resp = client.messages.create(
            model=model, max_tokens=max_tokens, system=system_prompt,
            messages=[{"role": "user", "content": content_blocks}],
        )
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        usage = getattr(resp, "usage", None)
        in_tok = getattr(usage, "input_tokens", 0) or 0
        out_tok = getattr(usage, "output_tokens", 0) or 0

    elif provider.startswith("Gemini"):
        if genai is None:
            raise RuntimeError("The 'google-genai' package is not installed. Run: pip install google-genai")
        client = genai.Client(api_key=api_key)
        resp = client.models.generate_content(
            model=model,
            contents=to_gemini_content(content_blocks),
            config=genai_types.GenerateContentConfig(system_instruction=system_prompt, max_output_tokens=max_tokens),
        )
        text = resp.text or ""
        usage = getattr(resp, "usage_metadata", None)
        in_tok = getattr(usage, "prompt_token_count", 0) or 0
        out_tok = getattr(usage, "candidates_token_count", 0) or 0

    elif provider.startswith("Local LLM"):
        if openai is None:
            raise RuntimeError("The 'openai' package is not installed. Run: pip install openai")
        # Ollama exposes an OpenAI-compatible /v1 endpoint alongside its own native API, so the
        # already-installed openai SDK can talk to it directly - no separate 'ollama' package
        # needed. It ignores the API key entirely, but the SDK requires a non-empty string.
        import local_llm
        base_url = (st.session_state.get("byok_base_url") or local_llm.OLLAMA_DEFAULT_BASE_URL).strip().rstrip("/")
        if not base_url.endswith("/v1"):
            base_url = base_url + "/v1"
        client = openai.OpenAI(api_key=api_key or "ollama-local", base_url=base_url)
        oai_content = to_openai_content(content_blocks)
        try:
            resp = client.chat.completions.create(
                model=model, max_tokens=max_tokens,
                messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": oai_content}],
            )
        except Exception as e:
            raise RuntimeError(
                f"Couldn't reach the local Ollama server at {base_url} ({e}). Open Settings > AI "
                "Provider (BYOK) and use the environment check there to confirm it's running and "
                "the model is pulled.")
        text = resp.choices[0].message.content or ""
        usage = getattr(resp, "usage", None)
        in_tok = getattr(usage, "prompt_tokens", 0) or 0
        out_tok = getattr(usage, "completion_tokens", 0) or 0

    elif provider.startswith("Other"):
        if openai is None:
            raise RuntimeError("The 'openai' package is not installed. Run: pip install openai")
        # Most "OpenAI-compatible" third-party/self-hosted providers (Together, Groq, Fireworks,
        # Azure OpenAI, a local vLLM server, etc.) implement the same request/response shape as
        # OpenAI's own API - the official openai SDK already supports pointing it at any base_url,
        # so no separate client library is needed for this option.
        base_url = (st.session_state.get("byok_base_url") or "").strip() or None
        if not base_url:
            raise RuntimeError("No base URL set for the custom endpoint. Add one in Settings or the "
                                "sign-in BYOK screen before using \"Other (OpenAI-compatible endpoint)\".")
        client = openai.OpenAI(api_key=api_key, base_url=base_url)
        oai_content = to_openai_content(content_blocks)
        resp = client.chat.completions.create(
            model=model, max_tokens=max_tokens,
            messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": oai_content}],
        )
        text = resp.choices[0].message.content or ""
        usage = getattr(resp, "usage", None)
        in_tok = getattr(usage, "prompt_tokens", 0) or 0
        out_tok = getattr(usage, "completion_tokens", 0) or 0

    else:  # "OpenAI (GPT)"
        if openai is None:
            raise RuntimeError("The 'openai' package is not installed. Run: pip install openai")
        client = openai.OpenAI(api_key=api_key)
        oai_content = to_openai_content(content_blocks)
        resp = client.chat.completions.create(
            model=model, max_tokens=max_tokens,
            messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": oai_content}],
        )
        text = resp.choices[0].message.content or ""
        usage = getattr(resp, "usage", None)
        in_tok = getattr(usage, "prompt_tokens", 0) or 0
        out_tok = getattr(usage, "completion_tokens", 0) or 0

    auth.log_token_usage(st.session_state.get("auth_email", ""), provider, model, in_tok, out_tok)
    return text


def extract_json_array(text):
    """Parses a JSON array out of raw model text. Large requests (many source documents, many
    categories/test cases in one call) can hit the model's output-token limit mid-response, which
    cuts the JSON off before its closing ']' - a hard json.loads() on that would just fail outright
    ("could not be parsed as JSON"), throwing away every test case the model DID finish generating.
    So on a straight parse failure, this falls back to salvaging whatever complete objects exist
    before the cutoff: walk backwards through the text to the last '}' that, combined with a closing
    ']', yields valid JSON, and return that partial-but-usable list instead of nothing at all."""
    start = text.find("[")
    if start == -1:
        return None
    end = text.rfind("]")
    if end != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            pass
    # Fallback: try progressively earlier "}" boundaries until one produces valid JSON (handles a
    # response truncated mid-object too, not just mid-array).
    snippet = text[start:]
    cursor = len(snippet)
    for _ in range(500):  # bounded to avoid pathological loops on huge/malformed text
        obj_end = snippet.rfind("}", 0, cursor)
        if obj_end == -1:
            break
        candidate = snippet[:obj_end + 1] + "]"
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, list) and parsed:
                return parsed
        except json.JSONDecodeError:
            pass
        cursor = obj_end
    return None


def extract_json_object(text):
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
