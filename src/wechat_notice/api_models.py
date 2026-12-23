"""Pydantic request/response models for the local HTTP API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class GroupCreate(BaseModel):
    account_id: str = Field(min_length=1, max_length=300)
    conversation_id: str = Field(min_length=1, max_length=500)
    name: str = Field(min_length=1, max_length=300)
    is_enterprise_group: bool = False
    enabled: bool = True

    @field_validator("account_id", "conversation_id", "name")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("不能为空")
        return value


class GroupUpdate(BaseModel):
    enabled: bool


class NoticeStatusUpdate(BaseModel):
    status: Literal["new", "done", "dismissed"]


class EventCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    start_at: str = Field(min_length=1, max_length=64)
    end_at: str | None = Field(default=None, max_length=64)
    all_day: bool = False
    description: str = Field(default="", max_length=10000)
    location: str = Field(default="", max_length=500)
    url: str = Field(default="", max_length=2000)
    reminder_minutes: list[int] | None = None


class EventUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    start_at: str | None = Field(default=None, max_length=64)
    end_at: str | None = Field(default=None, max_length=64)
    all_day: bool | None = None
    description: str | None = Field(default=None, max_length=10000)
    location: str | None = Field(default=None, max_length=500)
    url: str | None = Field(default=None, max_length=2000)
    reminder_minutes: list[int] | None = None


class SettingsUpdate(BaseModel):
    backfill_days: int | None = Field(default=None, ge=1, le=90)
    auto_add_events: bool | None = None
    auto_add_min_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    preferences_text: str | None = Field(default=None, max_length=4000)
    high_priority_keywords: str | None = Field(default=None, max_length=1000)
    low_priority_keywords: str | None = Field(default=None, max_length=1000)
    monitored_account: str | None = Field(default=None, max_length=300)
    default_reminder_minutes: int | None = Field(default=None, ge=0, le=43200)


class APIKeyUpdate(BaseModel):
    api_key: str = Field(min_length=8, max_length=512)

    @field_validator("api_key")
    @classmethod
    def _no_whitespace_only(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 8:
            raise ValueError("API Key 格式不正确")
        if "\n" in value or "\r" in value:
            raise ValueError("API Key 不能包含换行")
        return value

