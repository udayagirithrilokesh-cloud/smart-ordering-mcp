"""Genie agent loop: connects exclusively to /mcp via MCP SDK v2 + httpx2."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator
from typing import Any

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from openai import APIStatusError, APITimeoutError, AsyncOpenAI, RateLimitError
from sqlalchemy import select
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

from app.agent.constraints import merge_and_save_constraints
from app.agent.gate import PreviewState, cart_fingerprint, evaluate_place_order_gate
from app.agent.prompt import build_system_prompt
from app.config import get_settings
from app.models import ChatMessage, User
from app.schemas import CartOut
from app.services import cart as cart_svc
from app.services.guardrails import build_effective_constraints

MAX_STEPS = 8


def _tool_to_openai_schema(tool: Any) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": tool.input_schema or {"type": "object", "properties": {}},
        },
    }


def _extract_tool_output(result: Any) -> tuple[bool, Any]:
    if getattr(result, "is_error", False):
        text = ""
        for part in getattr(result, "content", []) or []:
            if getattr(part, "text", None):
                text += part.text
        return True, text or "Tool error"
    sc = getattr(result, "structured_content", None)
    if sc is not None:
        return False, sc
    text = ""
    for part in getattr(result, "content", []) or []:
        if getattr(part, "text", None):
            text += part.text
    try:
        return False, json.loads(text)
    except Exception:
        return False, text


def _load_history_and_preview(
    db: Session,
    user_id: str,
    conversation_id: str,
    limit: int = 16,
) -> tuple[list[dict[str, str]], PreviewState | None]:
    rows = db.execute(
        select(ChatMessage)
        .where(ChatMessage.user_id == user_id, ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.id.desc())
        .limit(limit)
    ).scalars().all()
    rows = list(reversed(rows))

    history: list[dict[str, str]] = []
    last_preview: PreviewState | None = None
    for row in rows:
        if row.role in ("user", "assistant"):
            history.append({"role": row.role, "content": row.content})
        meta = row.metadata_json or {}
        if meta.get("order_placed"):
            last_preview = None
        elif isinstance(meta.get("preview_state"), dict):
            ps = meta["preview_state"]
            if ps.get("confirmation_id") and ps.get("cart_hash"):
                last_preview = PreviewState(
                    confirmation_id=ps["confirmation_id"],
                    cart_hash=ps["cart_hash"],
                    total=int(ps.get("total", 0)),
                    budget=int(ps.get("budget", 0)),
                    over_budget=bool(ps.get("over_budget", False)),
                    requires_extra_confirmation=bool(ps.get("requires_extra_confirmation", False)),
                    approved_once=bool(ps.get("approved_once", False)),
                )
    return history, last_preview


def _format_second_yes_message(ps: PreviewState) -> str:
    reasons: list[str] = []
    if ps.requires_extra_confirmation:
        reasons.append(f"is above ₹{get_settings().high_value_threshold:,}")
    if ps.over_budget:
        reasons.append(f"exceeds your budget of ₹{ps.budget}")
    joined = " and ".join(reasons)
    return (
        f"Just to double-check: this order totals ₹{ps.total}, which {joined}. "
        "Please reply **yes** once more to confirm and place it, or tell me what to change."
    )


def _unwrap_exception(exc: BaseException) -> BaseException:
    """Unwrap single/nested ExceptionGroups created by anyio TaskGroups in the MCP client."""
    cur = exc
    while isinstance(cur, BaseExceptionGroup) and cur.exceptions:
        cur = cur.exceptions[0]
    return cur


async def _call_llm_with_retry(
    client: AsyncOpenAI,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
) -> Any:
    kwargs: dict[str, Any] = {"model": model, "messages": messages, "temperature": 0.1}
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"
    for attempt in range(2):
        try:
            return await client.chat.completions.create(**kwargs)
        except (RateLimitError, APITimeoutError):
            if attempt == 1:
                raise
            await asyncio.sleep(1.5)


async def run_chat_turn(
    db: Session,
    user: User,
    user_token: str,
    conversation_id: str,
    message_text: str,
    mcp_url: str,
    openai_client: AsyncOpenAI | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Run one Genie turn over MCP and yield structured SSE event dicts."""
    settings = get_settings()
    t0 = time.monotonic()

    # Load prior history & preview BEFORE saving the new user message.
    history, last_preview = _load_history_and_preview(db, user.id, conversation_id)

    # Persist extracted tightening constraints so /mcp enforces them on every tool call.
    extra = merge_and_save_constraints(db, user.id, conversation_id, message_text)
    eff = build_effective_constraints(user, extra)

    # Persist the user turn.
    db.add(ChatMessage(
        user_id=user.id,
        conversation_id=conversation_id,
        role="user",
        content=message_text,
        metadata_json=None,
    ))
    db.commit()

    current_cart = cart_svc.view_cart(db, user)
    gate = evaluate_place_order_gate(message_text, current_cart, user.address, last_preview)

    # Second explicit confirmation required for over-budget or >₹2,000 orders.
    if gate.needs_second_yes and last_preview is not None:
        reply = _format_second_yes_message(last_preview)
        updated_ps = PreviewState(
            confirmation_id=last_preview.confirmation_id,
            cart_hash=last_preview.cart_hash,
            total=last_preview.total,
            budget=last_preview.budget,
            over_budget=last_preview.over_budget,
            requires_extra_confirmation=last_preview.requires_extra_confirmation,
            approved_once=True,
        )
        db.add(ChatMessage(
            user_id=user.id,
            conversation_id=conversation_id,
            role="assistant",
            content=reply,
            metadata_json={"preview_state": updated_ps.__dict__, "tool_calls": []},
        ))
        db.commit()
        yield {"event": "assistant", "data": {"text": reply}}
        yield {"event": "cart", "data": current_cart.model_dump(mode="json")}
        yield {
            "event": "done",
            "data": {
                "tool_calls": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "latency_ms": int((time.monotonic() - t0) * 1000),
            },
        }
        return

    if openai_client is None and not settings.llm_api_key:
        err_msg = "LLM_API_KEY is not configured yet. Please add it in your environment."
        yield {"event": "error", "data": {"message": err_msg}}
        return

    client = openai_client or AsyncOpenAI(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        timeout=30.0,
    )

    tool_trace: list[dict[str, Any]] = []
    prompt_tokens = 0
    completion_tokens = 0
    new_preview_state: PreviewState | None = None
    order_placed = False
    final_reply = ""

    # Include compact current cart snapshot in context so the model knows what exists before acting.
    cart_summary = current_cart.model_dump(mode="json")
    sys_prompt = build_system_prompt(user, eff, can_place_order=gate.allow_place_order)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": f"{sys_prompt}\nCURRENT CART: {json.dumps(cart_summary)}"}
    ]
    messages.extend(history)
    messages.append({"role": "user", "content": message_text})

    try:
        async with httpx2.AsyncClient(
            headers={
                "Authorization": f"Bearer {user_token}",
                "X-Twiggy-Conversation-Id": conversation_id,
            },
            timeout=20.0,
            trust_env=False,
        ) as http_client:
            async with streamable_http_client(mcp_url, http_client=http_client) as (read, write, *_):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()

                    # Code gate: hide place_order completely unless gate approved it this turn.
                    openai_tools = [
                        _tool_to_openai_schema(t)
                        for t in listed.tools
                        if t.name != "place_order" or gate.allow_place_order
                    ]

                    for _step in range(MAX_STEPS):
                        resp = await _call_llm_with_retry(client, settings.llm_model, messages, openai_tools)
                        usage = getattr(resp, "usage", None)
                        if usage:
                            prompt_tokens += int(getattr(usage, "prompt_tokens", 0) or 0)
                            completion_tokens += int(getattr(usage, "completion_tokens", 0) or 0)

                        choice_msg = resp.choices[0].message
                        tool_calls = getattr(choice_msg, "tool_calls", None) or []

                        if not tool_calls:
                            final_reply = (choice_msg.content or "").strip()
                            break

                        messages.append({
                            "role": "assistant",
                            "content": choice_msg.content or "",
                            "tool_calls": [
                                {
                                    "id": tc.id,
                                    "type": "function",
                                    "function": {
                                        "name": tc.function.name,
                                        "arguments": tc.function.arguments or "{}",
                                    },
                                }
                                for tc in tool_calls
                            ],
                        })

                        for tc in tool_calls:
                            tname = tc.function.name
                            try:
                                targs = json.loads(tc.function.arguments or "{}")
                            except Exception:
                                targs = {}

                            # Hard defense-in-depth inside the loop as well.
                            if tname == "place_order":
                                if not gate.allow_place_order or not gate.confirmation_id:
                                    is_err = True
                                    payload = {"code": "GATE_BLOCKED", "message": "Order confirmation required from user."}
                                else:
                                    targs = {
                                        "confirmation_id": gate.confirmation_id,
                                        "acknowledge_high_value": gate.acknowledge_high_value,
                                        "acknowledge_over_budget": gate.acknowledge_over_budget,
                                    }
                                    yield {"event": "tool_call", "data": {"name": tname, "args": targs}}
                                    tres = await session.call_tool(tname, targs)
                                    is_err, payload = _extract_tool_output(tres)
                                    if not is_err:
                                        order_placed = True
                                        new_preview_state = None
                            else:
                                yield {"event": "tool_call", "data": {"name": tname, "args": targs}}
                                tres = await session.call_tool(tname, targs)
                                is_err, payload = _extract_tool_output(tres)

                            tool_trace.append({"name": tname, "args": targs, "is_error": is_err, "result": payload})
                            yield {
                                "event": "tool_result",
                                "data": {"name": tname, "is_error": is_err, "result": payload},
                            }

                            if tname == "preview_order" and not is_err and isinstance(payload, dict):
                                refreshed_cart = cart_svc.view_cart(db, user)
                                new_preview_state = PreviewState(
                                    confirmation_id=payload["confirmation_id"],
                                    cart_hash=cart_fingerprint(refreshed_cart, user.address),
                                    total=int(payload["total"]),
                                    budget=int(payload.get("budget", eff.budget)),
                                    over_budget=bool(payload.get("over_budget", False)),
                                    requires_extra_confirmation=bool(payload.get("requires_extra_confirmation", False)),
                                    approved_once=False,
                                )
                                yield {"event": "preview", "data": payload}

                            messages.append({
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "content": json.dumps(payload, default=str),
                            })
                    else:
                        final_reply = final_reply or "I ran several steps and paused here. Please tell me how you'd like to proceed."

    except (KeyboardInterrupt, SystemExit, asyncio.CancelledError):
        raise
    except BaseException as exc:
        inner = _unwrap_exception(exc)
        logger.exception("Genie turn failed: %s: %s", type(inner).__name__, inner)
        if isinstance(inner, (RateLimitError, APITimeoutError)):
            final_reply = "The AI service is temporarily busy or rate-limited. Please wait a few seconds and try again."
        elif isinstance(inner, APIStatusError):
            final_reply = f"The AI service returned an error ({inner.status_code}). Please try again."
        else:
            final_reply = f"Something went wrong while processing your request: {type(inner).__name__}."
        yield {"event": "error", "data": {"message": final_reply}}

    if not final_reply:
        final_reply = "Could you clarify what you'd like to order?"

    meta: dict[str, Any] = {"tool_calls": tool_trace}
    if order_placed:
        meta["order_placed"] = True
    elif new_preview_state is not None:
        meta["preview_state"] = new_preview_state.__dict__
    elif last_preview is not None and not order_placed:
        # Preserve prior preview state if the cart wasn't modified (e.g. a question turn).
        after_cart = cart_svc.view_cart(db, user)
        if cart_fingerprint(after_cart, user.address) == last_preview.cart_hash:
            meta["preview_state"] = last_preview.__dict__

    db.add(ChatMessage(
        user_id=user.id,
        conversation_id=conversation_id,
        role="assistant",
        content=final_reply,
        metadata_json=meta,
    ))
    db.commit()

    latest_cart: CartOut = cart_svc.view_cart(db, user)
    yield {"event": "assistant", "data": {"text": final_reply}}
    yield {"event": "cart", "data": latest_cart.model_dump(mode="json")}
    yield {
        "event": "done",
        "data": {
            "tool_calls": len(tool_trace),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "order_placed": order_placed,
        },
    }
