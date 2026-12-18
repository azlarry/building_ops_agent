"""Memory tools: search_memory (read) and save_memory (write).

save_memory is a write: the policy queues it, and the operator's approval is
the confirmation DESIGN_SPEC section 6 asks for. When it is proposed, its
preview looks for a confirmed memory that says the same thing; if there is
one and the call does not say whether it replaces it (`supersedes`), the
proposal is refused with the candidates, so a correction cannot leave the old
fact and the new one both active without anyone deciding.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

from bops.memory import KINDS, Memory, MemoryStoreError
from bops.tools.registry import Registry, Tier, Tool, ToolContext, ToolError


def memory_of(ctx: ToolContext) -> Memory:
    return ctx.memory if ctx.memory is not None else Memory(ctx.store)


# -- search_memory ---------------------------------------------------------------


class SearchMemoryArgs(BaseModel):
    query: str = Field(..., min_length=1, max_length=300,
                       description="What to look for, in plain words.")
    kind: Optional[Literal["fact", "preference", "episode"]] = Field(
        None, description="Only this kind of memory.")
    limit: int = Field(5, ge=1, le=10)


def search_memory(ctx: ToolContext, args: SearchMemoryArgs) -> dict:
    mem = memory_of(ctx)
    kinds = (args.kind,) if args.kind else KINDS
    hits = mem.retrieve(args.query, ctx.now, k=args.limit, kinds=kinds)
    mem.mark_used([h.memory["id"] for h in hits], ctx.now)
    return {"count": len(hits), "memories": [
        {"id": h.memory["id"], "kind": h.memory["kind"], "text": h.memory["text"],
         "confirmed": h.memory["confirmed"], "source": h.memory["source"],
         "written": h.memory["sim_time"], "entities": h.memory["entities"],
         "found_by": h.why} for h in hits]}


# -- save_memory -----------------------------------------------------------------


class SaveMemoryArgs(BaseModel):
    text: str = Field(..., min_length=3, max_length=500,
                      description="The fact or preference, as one short sentence that "
                                  "stands on its own.")
    kind: Literal["fact", "preference"] = Field(
        "fact", description="fact: something true about the building; preference: how "
                            "the operator wants things done.")
    entities: list[str] = Field(
        default_factory=list, max_length=8,
        description="What it is about: device, sensor or zone ids (tstat_2B, zone_2B) "
                    "and names of places or things (server_closet).")
    supersedes: Optional[int] = Field(
        None, ge=0, description="Id of the memory this corrects or replaces; 0 if it "
                                "replaces none.")
    reason: str = Field("", max_length=500,
                        description="Why, in one sentence, for the operator who confirms it.")

    @field_validator("kind", mode="before")
    @classmethod
    def _lower(cls, v):
        return v.strip().lower() if isinstance(v, str) else v


def preview_save_memory(ctx: ToolContext, args: SaveMemoryArgs) -> dict:
    mem = memory_of(ctx)
    if args.supersedes:
        old = mem.get(args.supersedes)
        if old is None or old["status"] != "active":
            raise ToolError(f"memory #{args.supersedes} does not exist or is no longer "
                            "active; search_memory shows the current ones")
        return {"replaces": {"id": old["id"], "kind": old["kind"], "text": old["text"]}}
    similar = mem.similar(args.text, args.kind, ctx.now, args.entities)
    if similar and args.supersedes is None:
        listed = "; ".join(f"memory {m['id']}: {m['text']}" for m in similar)
        raise ToolError(
            f"Not queued: confirmed memories on the same subject already exist "
            f"({listed}). Call save_memory again with supersedes=<id> if the new one "
            f"corrects or replaces one of them, or supersedes=0 if it is a separate "
            f"{args.kind}.")
    return {"similar_kept": similar} if similar else {}


def save_memory(ctx: ToolContext, args: SaveMemoryArgs) -> dict:
    """Runs only with a grant: the operator confirmed it."""
    grant = ctx.grant
    try:
        m = memory_of(ctx).add(
            args.text, args.kind, now=ctx.now, source="agent", confirmed=True,
            entities=args.entities, run_id=ctx.run_id,
            approval_id=grant.approval_id if grant else None,
            supersedes=args.supersedes or None)
    except MemoryStoreError as e:
        raise ToolError(str(e)) from e
    return {"memory_id": m["id"], "kind": m["kind"], "text": m["text"],
            "entities": m["entities"], "supersedes": m["supersedes"], "confirmed": True}


def register_memory_tools(registry: Registry) -> Registry:
    registry.register(Tool(
        "search_memory",
        "Search what the operator has told you in earlier sessions (facts, preferences) "
        "and notes of earlier runs (episodes).",
        Tier.READ, SearchMemoryArgs, search_memory, timeout_s=20.0))
    registry.register(Tool(
        "save_memory",
        "Remember a lasting fact or preference the operator stated, for later sessions. "
        "The operator confirms it before it is saved.",
        Tier.WRITE, SaveMemoryArgs, save_memory, timeout_s=20.0,
        preview=preview_save_memory))
    return registry
