"""Pydantic models for project management."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field


class Milestone(BaseModel):
    milestone_id: str = ""
    project_id: str = ""
    title: str
    status: str = "pending"
    due_date: Optional[str] = None
    completed_at: Optional[str] = None
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())


class ScheduledTask(BaseModel):
    task_id: str = ""
    title: str
    description: str = ""
    status: str = "pending"
    priority: str = "medium"
    due_date: Optional[str] = None
    recurrence: Optional[str] = None
    project_id: Optional[str] = None
    owner: str = ""
    owner_person_id: Optional[str] = None
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())


class CommitmentRecord(BaseModel):
    commitment_id: str = ""
    task_id: Optional[str] = None
    title: str
    status: str = "open"
    priority: str = "medium"
    due_date: Optional[str] = None
    project_id: Optional[str] = None
    owner: str = ""
    owner_person_id: Optional[str] = None
    origin_type: str = ""
    origin_ref: str = ""
    notes: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now().isoformat())


class Project(BaseModel):
    project_id: str = ""
    name: str
    description: str = ""
    status: str = "active"
    priority: str = "medium"
    deadline: Optional[str] = None
    instructions: str = ""
    visibility: str = "private"
    knowledge_mode: str = "curated"
    goals: list[str] = Field(default_factory=list)
    milestones: list[Milestone] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now().isoformat())

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump()


class ProjectKnowledgeSource(BaseModel):
    source_id: str = ""
    project_id: str
    source_type: str = "file"
    source_ref: str
    title: str = ""
    summary: str = ""
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    status: str = "active"
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now().isoformat())


class ProjectMember(BaseModel):
    project_id: str
    member_id: str
    display_name: str = ""
    role: str = "can_use"
    status: str = "active"
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now().isoformat())


class ProjectSessionLink(BaseModel):
    project_id: str
    session_id: str
    title: str = ""
    role: str = "chat"
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now().isoformat())
