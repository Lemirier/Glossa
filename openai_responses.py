"""Translate Glossa turns to OpenAI's stateless Responses API."""

from __future__ import annotations

import base64
import io
import json
from collections.abc import Iterable, Iterator

from PIL import Image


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
        payload["tools"] = [{"type": "function", **tool["function"], "strict": False} for tool in tools]
        payload["include"] = ["reasoning.encrypted_content"]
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
        elif kind in {"error", "response.failed"}:
            error = event.get("response", {}).get("error") or event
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
            if incomplete and (response.get("incomplete_details") or {}).get("reason") != "max_output_tokens":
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
            usage = response.get("usage") or {}
            yield {
                "done": True, "done_reason": "length" if incomplete else "stop",
                "message": {"tool_calls": [{"id": call["call_id"], "function": {"name": call["name"],
                             "arguments": call["arguments"]}} for call in calls if not incomplete]},
                "prompt_eval_count": usage.get("input_tokens"), "eval_count": usage.get("output_tokens"),
            }
            return
