"""Persistent policy, execution journal and minimal external deletion outbox."""

import datetime as dt
import os
import re
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from open_webui.internal.db import Base
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import JSON, BigInteger, Column, Integer, String, Text


class Policy(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    enabled: bool = True
    retention_days: int = Field(30, ge=1, le=36500)
    cleanup_files: bool = True
    include_archived: bool = True
    protect_pinned: bool = True
    protect_knowledge: bool = True
    dry_run: bool = True
    schedule: str = '0 3 * * *'
    timezone: str = Field('Europe/Berlin', max_length=100)
    catch_up: bool = False

    @field_validator('schedule')
    @classmethod
    def daily(cls, value):
        if not re.fullmatch(r'[0-5]?\d (?:[01]?\d|2[0-3]) \* \* \*', value, re.ASCII):
            raise ValueError('Expected minute hour * * *')
        return value

    @field_validator('timezone')
    @classmethod
    def zone(cls, value):
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError('Unknown IANA timezone') from exc
        return value

    @classmethod
    def defaults(cls):
        values = {}
        for name, field in cls.model_fields.items():
            key = 'DATA_RETENTION_' + ('DAYS' if name == 'retention_days' else name.upper())
            if key in os.environ:
                value = os.environ[key]
                if field.annotation is bool:
                    if value.lower() not in ('true', 'false'):
                        raise ValueError(key)
                    value = value.lower() == 'true'
                elif field.annotation is int:
                    value = int(value)
                values[name] = value
        return cls(**values)

    def next_run(self, now: int) -> int | None:
        if not self.enabled:
            return None
        minute, hour = map(int, self.schedule.split()[:2])
        zone = ZoneInfo(self.timezone)
        today = dt.datetime.fromtimestamp(now, zone)
        # First fold only. Skip nonexistent wall times on spring-forward days.
        for offset in range(4):
            candidate = (today + dt.timedelta(days=offset)).replace(
                hour=hour, minute=minute, second=0, microsecond=0, fold=0
            )
            stamp = int(candidate.timestamp())
            if stamp > now and dt.datetime.fromtimestamp(stamp, zone) == candidate:
                return stamp
        raise ValueError('No valid daily execution')


class RetentionState(Base):
    __tablename__ = 'retention_state'
    id = Column(Integer, primary_key=True)
    policy = Column(JSON)
    next_run = Column(BigInteger)
    active = Column(String(36))
    heartbeat = Column(BigInteger)
    last_attempt = Column(BigInteger)
    last_success = Column(BigInteger)


class RetentionJob(Base):
    __tablename__ = 'retention_job'
    id = Column(String(36), primary_key=True)
    mode = Column(String(16), nullable=False)
    actor = Column(Text, nullable=False)
    status = Column(String(32), nullable=False)
    started = Column(BigInteger, nullable=False, index=True)
    finished = Column(BigInteger)
    policy = Column(JSON, nullable=False)
    report = Column(JSON, nullable=False)


class RetentionFile(Base):
    __tablename__ = 'retention_file'
    id = Column(String(36), primary_key=True)
    owner = Column(Text, nullable=False)
    path = Column(Text, nullable=False)
    updated = Column(BigInteger, nullable=False)
    indexed = Column(Integer, nullable=False)
    stage = Column(String(16), nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    retry_at = Column(BigInteger, nullable=False, default=0, index=True)
    error = Column(String(40))


class Report(BaseModel):
    scanned: int = 0
    expired: int = 0
    eligible_chats: int = 0
    protected_chats: int = 0
    locked: int = 0
    pinned: int = 0
    knowledge: int = 0
    shared: int = 0
    eligible_files: int = 0
    eligible_vectors: int = 0
    estimated_bytes: int = 0
    deleted_chats: int = 0
    deleted_files: int = 0
    deleted_vectors: int = 0
    reclaimed_bytes: int = 0
    retries: int = 0
    skipped: dict[str, int] = Field(default_factory=dict)
    errors: dict[str, int] = Field(default_factory=dict)
    duration_ms: int = 0

    def count(self, reason, *, error=False):
        counts = self.errors if error else self.skipped
        counts[reason] = counts.get(reason, 0) + 1


class Job(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    mode: Literal['preview', 'dry_run', 'cleanup', 'scheduled']
    status: str
    started: int
    finished: int | None
    policy: Policy
    report: Report
