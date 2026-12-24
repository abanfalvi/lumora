import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .. import models

router = APIRouter(prefix="/api/models")


def _settings() -> dict:
    catalog = models.catalog()
    groups = []
    for group_id, group in models.GROUPS.items():
        options = [
            {
                "id": option["id"],
                "name": option["name"],
                "price": option["price"].get(group.output),
            }
            for option in models.options(group_id)
        ]
        selected = models.model_for(group_id)
        groups.append(
            {
                "id": group_id,
                "label": group.label,
                "used_by": group.used_by,
                "model": selected,
                # A provider can withdraw a model that was chosen earlier.
                "listed": catalog["fetched_at"] is None
                or any(option["id"] == selected for option in options),
                "options": options,
            }
        )
    return {"groups": groups, "fetched_at": catalog["fetched_at"]}


@router.get("")
def get_models():
    return _settings()


# The group src/orchestration builds the orchestrator's model from.
ORCHESTRATOR_GROUP = "reasoning"


@router.get("/orchestrator")
def get_orchestrator_model():
    """The model the orchestrator currently runs on, with its display name."""
    selected = models.model_for(ORCHESTRATOR_GROUP)
    name = next(
        (
            option["name"]
            for option in models.options(ORCHESTRATOR_GROUP)
            if option["id"] == selected
        ),
        selected,
    )
    return {"id": selected, "name": name}


class SelectionIn(BaseModel):
    model: str = Field(min_length=1)


@router.put("/{group_id}")
def select_model(group_id: str, body: SelectionIn):
    if group_id not in models.GROUPS:
        raise HTTPException(404, f"Unknown model group: {group_id}")
    try:
        models.select(group_id, body.model)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return _settings()


@router.post("/refresh")
def refresh_models():
    try:
        models.refresh_catalog()
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise HTTPException(502, f"Could not fetch OpenRouter's model list: {exc}")
    return _settings()
