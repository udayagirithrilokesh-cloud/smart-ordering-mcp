"""SSE chat API endpoints for Twiggy Genie."""

import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.agent.loop import run_chat_turn
from app.auth import extract_bearer_from_header, get_current_user
from app.config import get_settings
from app.db import get_db
from app.models import ChatMessage, ConversationConstraint, User

router = APIRouter(prefix="/api/chat", tags=["chat"])


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1500)
    conversation_id: str | None = Field(default=None, max_length=64)


def _resolve_mcp_url(request: Request) -> str:
    configured = get_settings().internal_mcp_url.strip()
    if configured:
        return configured
    # Always call loopback inside the same container so Render's TLS proxy isn't bounced through.
    server = request.scope.get("server")
    port = server[1] if server and len(server) >= 2 and server[1] else 8000
    return f"http://127.0.0.1:{port}/mcp"


@router.post("")
async def chat_stream(
    body: ChatRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    raw_token = extract_bearer_from_header(request.headers.get("authorization"))
    if not raw_token:
        raise HTTPException(status_code=401, detail="Missing bearer token")

    conv_id = (body.conversation_id or "").strip() or f"conv-{uuid.uuid4().hex[:12]}"
    mcp_url = _resolve_mcp_url(request)

    async def event_gen():
        yield f"event: meta\ndata: {json.dumps({'conversation_id': conv_id})}\n\n"
        async for evt in run_chat_turn(
            db=db,
            user=user,
            user_token=raw_token,
            conversation_id=conv_id,
            message_text=body.message.strip(),
            mcp_url=mcp_url,
        ):
            name = evt["event"]
            data = json.dumps(evt["data"], default=str)
            yield f"event: {name}\ndata: {data}\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/history")
def chat_history(
    conversation_id: str = Query(..., min_length=1, max_length=64),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    rows = db.execute(
        select(ChatMessage)
        .where(ChatMessage.user_id == user.id, ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.id.asc())
        .limit(100)
    ).scalars().all()
    return {
        "conversation_id": conversation_id,
        "messages": [
            {
                "role": r.role,
                "content": r.content,
                "metadata": r.metadata_json,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ],
    }


@router.post("/reset")
def chat_reset(
    conversation_id: str = Query(..., min_length=1, max_length=64),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    db.execute(
        delete(ChatMessage).where(
            ChatMessage.user_id == user.id,
            ChatMessage.conversation_id == conversation_id,
        )
    )
    db.execute(
        delete(ConversationConstraint).where(
            ConversationConstraint.user_id == user.id,
            ConversationConstraint.conversation_id == conversation_id,
        )
    )
    db.commit()
    return {"ok": True, "conversation_id": conversation_id}
