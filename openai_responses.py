"""Translate Glossa turns to OpenAI's stateless Responses API."""

from __future__ import annotations

import base64
import io
import json
import re
from collections.abc import Iterable, Iterator
from decimal import Decimal
from urllib.parse import quote, urlsplit

from PIL import Image


# USD per million tokens at Standard pricing, checked 2026-12-07.
# https://developers.openai.com/api/docs/models/gpt-6.2-sol
# https://developers.openai.com/api/docs/models/gpt-6.2-astra
# Columns: ordinary input, cache read, 30-minute write, output.
_TOKEN_RATES = {
    "gpt-6.2-sol": (2, Decimal("0.1"), Decimal("2.5"), 10),
    "gpt-6.2-astra": (8, Decimal("0.4"), 10, 40),
}


def response_cost_usd(response: dict) -> Decimal | None:
    model = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", str(response.get("model") or ""))
    rates = _TOKEN_RATES.get(model)
    tier = response.get("service_tier")
    usage = response.get("usage")
    if not rates or tier not in (None, "default", "standard", "priority", "fast") or not isinstance(usage, dict):
        return None
    details = usage.get("input_tokens_details")
    if not isinstance(details, dict):
        return None
    inputs, outputs = usage.get("input_tokens"), usage.get("output_tokens")
    reads, writes = details.get("cached_tokens"), details.get("cache_write_tokens")
    if any(type(n) is not int or n < 0 for n in (inputs, outputs, reads, writes)):
        return None
    ordinary = inputs - reads - writes
    if ordinary < 0 or usage.get("total_tokens", inputs + outputs) != inputs + outputs:
        return None

    # Glossa uses the default 30-minute lifetime when no TTL breakdown is supplied.
    long_writes = 0
    breakdown = details.get("cache_write_tokens_details")
    if breakdown is not None:
        if not isinstance(breakdown, dict):
            return None
        short_writes, long_writes = breakdown.get("ttl_30m_tokens"), breakdown.get("ttl_12h_tokens")
        if any(type(n) is not int or n < 0 for n in (short_writes, long_writes)) or short_writes + long_writes != writes:
            return None

    input_rate, read_rate, write_rate, output_rate = rates
    # A 12-hour write costs twice a 30-minute write. Reasoning is already in outputs.
    input_cost = ordinary * input_rate + reads * read_rate + (writes + long_writes) * write_rate
    output_cost = outputs * output_rate
    if inputs > 272_000:
        input_cost *= 2
        output_cost *= Decimal("1.5")
    tier_multiplier = 2 if tier in ("fast", "priority") else 1
    token_cost = (input_cost + output_cost) * tier_multiplier / 1_000_000
    search_cost = Decimal(0)
    for item in response.get("output") or []:
        if item.get("type") == "web_search_call":
            action = (item.get("action") or {}).get("type")
            if item.get("status") != "completed" or action not in {"search", "open_page", "find_in_page"}:
                return None
            if action == "search":
                search_cost += Decimal("0.01")
    return token_cost + search_cost


class ResponsesError(RuntimeError):
    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


def responses_http_error(status: int) -> ResponsesError:
    errors = {
        400: ("远端 API 拒绝了模型或请求参数", "remote_bad_request"),
        401: ("远端 API 密钥无效", "remote_auth"),
        403: ("远端 API 拒绝了当前密钥的访问", "remote_auth"),
        404: ("远端接口或模型不可用，请检查所选模型 ID", "remote_model_unavailable"),
        429: ("远端 API 额度不足或请求过于频繁", "remote_rate_limited"),
    }
    message, code = errors.get(status, (f"远端 API 返回 HTTP {status}", "provider_http_error"))
    return ResponsesError(message, code)


def _image_url(part: dict) -> str:
    url = part["image_url"]["url"]
    if url.startswith("data:image/bmp;base64,"):
        # Glossa accepts BMP attachments. The Responses API accepts PNG for
        # the same pixels; retain their dimensions without lossy conversion.
        data = base64.b64decode(url.split(",", 1)[1], validate=True)
        with Image.open(io.BytesIO(data)) as image, io.BytesIO() as output:
            image.save(output, format="PNG")
            return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")
    return url


def responses_input(messages: list[dict]) -> list[dict]:
    items = []
    call_ids = {}
    for message in messages:
        role = message["role"]
        content = message.get("content") or ""
        if role == "tool":
            call_id = message.get("tool_call_id")
            if not call_id:
                raise ResponsesError("工具结果缺少对应的调用", "provider_invalid_tool_call")
            items.append({"type": "function_call_output", "call_id": call_ids.get(call_id, call_id),
                          "output": content})
            continue
        if calls := message.get("tool_calls"):
            # The local transcript uses stable synthetic IDs. Replay original
            # response items verbatim (including encrypted reasoning) and map
            # each following tool result back to the provider's call_id.
            if native_items := message.get("response_items"):
                native_calls = [item for item in native_items if item["type"] == "function_call"]
                if len(calls) != len(native_calls):
                    raise ResponsesError("工具调用与推理上下文不一致", "provider_invalid_tool_call")
                items.extend(native_items)
                for call, native in zip(calls, native_calls):
                    call_ids[call["id"]] = native["call_id"]
            else:
                if content:
                    items.append({"role": role, "content": content})
                for call in calls:
                    function = call["function"]
                    items.append({"type": "function_call", "call_id": call["id"],
                                  "name": function["name"], "arguments": function["arguments"]})
            continue
        if isinstance(content, list):
            # llama_chat_messages already normalized and validated attachments.
            content = [
                {"type": "input_image", "image_url": _image_url(part)}
                if part["type"] == "image_url" else {"type": "input_text", "text": part["text"]}
                for part in content
            ]
        items.append({"role": role, "content": content})
    return items


def responses_payload(cfg, messages: list[dict], schema: dict | None, tools: list[dict] | None) -> dict:
    payload = {
        "model": cfg.model_name,
        "input": responses_input(messages),
        "reasoning": {"effort": cfg.thinking},
        "max_output_tokens": cfg.max_tokens,
        "stream": True,
        "store": False,
    }
    if tools:
        payload["tools"] = []
        for tool in tools:
            if tool["type"] == "web_search":
                payload["tools"].append({"type": "web_search"})
                if tool.get("required"):
                    payload["tool_choice"] = {"type": "web_search"}
            else:
                payload["tools"].append({"type": "function", "strict": False, **tool["function"]})
        payload["include"] = ["reasoning.encrypted_content"]
        names = {tool.get("name") for tool in payload["tools"]}
        # Glossa executes a mutation on its own. Apply the same constraint
        # when a workspace write is offered alongside general chat tools.
        if names & {"workspace_write", "workspace_test", "workspace_mkdir", "workspace_move", "workspace_delete",
                    "request_permission", "window_click", "window_type"}:
            payload["parallel_tool_calls"] = False
    if schema:
        payload["text"] = {"format": {"type": "json_schema", "name": "glossa_response",
                                      "schema": schema, "strict": False}}
    return payload


def _stream_data(lines: Iterable[bytes | str]) -> Iterator[dict]:
    fields = []
    for raw in lines:
        line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        if line.startswith("data:"):
            fields.append(line[5:].lstrip(" "))
        elif not line and fields:
            data = "\n".join(fields)
            fields.clear()
            if data == "[DONE]":
                return
            try:
                event = json.loads(data)
                if not isinstance(event, dict):
                    raise ValueError
            except ValueError as exc:
                raise ResponsesError("远端流包含无效事件", "provider_invalid_stream") from exc
            yield event


def _cited_text(part: dict, citations: dict[str, dict]) -> str:
    text = part.get("text") or ""
    insertions: dict[int, list[str]] = {}
    for note in part.get("annotations") or []:
        if note.get("type") != "url_citation":
            continue
        url = note.get("url")
        if not isinstance(url, str) or re.search(r"[\s\\\x00-\x1f]", url):
            continue
        try:
            address = urlsplit(url)
            if address.scheme not in {"http", "https"} or not address.hostname or address.username is not None:
                continue
        except ValueError:
            continue
        citations.setdefault(url, {"url": url, "title": note.get("title") or address.hostname})
        start, end = note.get("start_index"), note.get("end_index")
        if type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(text):
            start, end = 0, len(text)
        # The API often supplies ready-made Markdown. Other responses annotate
        # a prose span; preserve it and insert the link at the cited position.
        if "](" + url + ")" in text[max(0, start - 2):end + 2]:
            continue
        target = quote(url, safe=":/?#@!$&'*+,;=%~-._")
        label = address.hostname.replace("[", "").replace("]", "")
        link = f" [{label}]({target})"
        links = insertions.setdefault(end, [])
        if link not in links:
            links.append(link)
    for end in sorted(insertions, reverse=True):
        text = text[:end] + "".join(insertions[end]) + text[end:]
    return text


def _response_metrics(response):
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return {}
    details = usage.get("output_tokens_details")
    return {"prompt_eval_count": usage.get("input_tokens"), "eval_count": usage.get("output_tokens"),
            "reasoning_tokens": details.get("reasoning_tokens") if isinstance(details, dict) else None}


def responses_events(lines: Iterable[bytes | str], continuation: list[dict]) -> Iterator[dict]:
    """Adapt Responses SSE to Glossa's stream collector; only normal text is visible."""
    visible = []
    for event in _stream_data(lines):
        kind = event.get("type")
        if kind in {"response.output_text.delta", "response.refusal.delta"}:
            delta = event.get("delta", "")
            if isinstance(delta, str) and delta:
                visible.append(delta)
                yield {"message": {"content": delta}}
        elif kind == "response.web_search_call.in_progress":
            yield {"web_search_started": True}
        elif kind in {"error", "response.failed"}:
            response = event.get("response") or {}
            if metrics := _response_metrics(response):
                yield metrics
            error = response.get("error") or event
            code = error.get("code")
            if code in {"rate_limit_exceeded", "insufficient_quota"}:
                raise responses_http_error(429)
            if code == "model_not_found":
                raise responses_http_error(404)
            if code == "context_length_exceeded":
                raise ResponsesError("远端模型上下文已满", "provider_context_overflow")
            raise ResponsesError("远端模型请求失败", "provider_stream_error")
        elif kind in {"response.completed", "response.incomplete"}:
            response = event["response"]
            incomplete = kind == "response.incomplete"
            metrics = _response_metrics(response)
            if incomplete and (response.get("incomplete_details") or {}).get("reason") != "max_output_tokens":
                if metrics:
                    yield metrics
                raise ResponsesError("远端模型未完成回答", "provider_stream_incomplete")
            output = response.get("output") or []
            calls = [item for item in output if item["type"] == "function_call"]
            if calls and not incomplete:
                continuation.extend(output)
            final_text = "".join(
                part.get("text", "") if part.get("type") == "output_text" else part.get("refusal", "")
                for item in output if item.get("type") == "message" for part in item.get("content", [])
            )
            emitted = "".join(visible)
            if final_text and not final_text.startswith(emitted):
                raise ResponsesError("远端流与最终回答不一致", "provider_invalid_stream")
            if tail := final_text[len(emitted):]:
                yield {"message": {"content": tail}}
            citations = {}
            cited_text = "".join(
                _cited_text(part, citations) if part.get("type") == "output_text" else part.get("refusal", "")
                for item in output if item.get("type") == "message" for part in item.get("content", [])
            )
            yield {
                "done": True, "done_reason": "length" if incomplete else "stop",
                "message": {"tool_calls": [{"id": call["call_id"], "function": {"name": call["name"],
                             "arguments": call["arguments"]}} for call in calls if not incomplete]},
                **metrics,
                "estimated_cost_usd": response_cost_usd(response),
                "searched_web": any(item.get("type") == "web_search_call" and item.get("status") == "completed"
                                    for item in output),
                "web_citations": tuple(citations.values()),
                "cited_content": cited_text if cited_text != final_text else None,
            }
            return
