"""Bounded, single-process conversation storage with explicit request leases.

A lease is acquired before returning a streaming response and closed by the
response's ASGI lifetime, including disconnects before the first body chunk.
This is not persistence, authentication, or multi-worker coordination.
"""
from dataclasses import dataclass, field
from _thread import LockType
from threading import Lock
from time import monotonic
from typing import Callable


class SessionError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class Session:
    id: str
    methodology: str
    system_prompt: str
    messages: list[dict] = field(default_factory=list)
    profile: dict = field(default_factory=dict)
    last_access: float = field(default_factory=monotonic)
    lock: LockType = field(default_factory=Lock, repr=False)


class SessionLease:
    def __init__(self, store: "SessionStore", session: Session, *, initial=False):
        self.store = store
        self.session = session
        self.initial = initial
        self.closed = False
        self._close_lock = Lock()

    def commit(self, messages: list[dict]) -> bool:
        """Never let a late background chunk mutate a released conversation."""
        with self._close_lock:
            if self.closed:
                return False
            self.session.messages = messages
            return True

    def close(self):
        # A generator and its response may both attempt cleanup. Never release
        # a later request's lock on the second attempt.
        with self._close_lock:
            if self.closed:
                return
            self.closed = True
            if self.initial and not self.session.messages:
                self.store.discard(self.session)
            self.session.last_access = self.store.clock()
            self.session.lock.release()

    def __enter__(self):
        return self.session

    def __exit__(self, *_):
        self.close()


class SessionStore:
    def __init__(self, capacity=128, ttl=3600, clock: Callable[[], float] = monotonic):
        if capacity < 1 or ttl <= 0:
            raise ValueError("capacity and ttl must be positive")
        self.capacity = capacity
        self.ttl = ttl
        self.clock = clock
        self._sessions: dict[str, Session] = {}
        self._lock = Lock()

    def _prune(self):
        now = self.clock()
        for sid, session in list(self._sessions.items()):
            if now - session.last_access > self.ttl and session.lock.acquire(False):
                try:
                    del self._sessions[sid]
                finally:
                    session.lock.release()

    def create(self, sid: str, methodology: str, system_prompt: str) -> SessionLease:
        with self._lock:
            self._prune()
            if sid in self._sessions:
                raise SessionError(409, "Сессия уже существует. Начните новую сессию.")
            if len(self._sessions) >= self.capacity:
                raise SessionError(503, "Достигнут лимит сессий. Повторите позже.")
            session = Session(sid, methodology, system_prompt, last_access=self.clock())
            session.lock.acquire()
            self._sessions[sid] = session
            return SessionLease(self, session, initial=True)

    def acquire(self, sid: str) -> SessionLease:
        with self._lock:
            self._prune()
            session = self._sessions.get(sid)
            if session is None:
                raise SessionError(404, "Сессия не найдена или истекла. Начните новую.")
            if not session.lock.acquire(False):
                raise SessionError(409, "Сессия занята. Дождитесь окончания ответа.")
            session.last_access = self.clock()
            return SessionLease(self, session)

    def discard(self, session: Session):
        with self._lock:
            if self._sessions.get(session.id) is session:
                del self._sessions[session.id]
