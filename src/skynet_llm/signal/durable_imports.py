"""Checkpoint admitted imports in PostgreSQL and resume them after a restart."""

from contextlib import contextmanager

from pydantic import TypeAdapter

from . import dto
from .imports import ImportJobState, ImportService, _SourceClaim
from .ports import DialogueAttributes

JOBS = TypeAdapter(dict[str, ImportJobState])
CLAIMS = TypeAdapter(dict[str, _SourceClaim])


class DurableImportService(ImportService):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        saved = self.repository.state("imports", {})
        self.store._jobs.update(JOBS.validate_python(saved.get("jobs", {})))
        self.store._sources.update(CLAIMS.validate_python(saved.get("claims", {})))
        self.store._attributes.update(
            {
                key: DialogueAttributes.model_validate(value)
                for key, value in saved.get("attributes", {}).items()
            }
        )
        self.store._counter = saved.get("counter", 0)
        for job in self.store._jobs.values():
            self.store._keys[job.idempotency_key] = job.id
            if job.running or job.status in {
                dto.ImportStatus.QUEUED,
                dto.ImportStatus.PROCESSING,
            }:
                job.running = False
                job.status = dto.ImportStatus.QUEUED
                for state in job.segments:
                    if state.status == "processing":
                        state.status = "queued"

    def checkpoint(self):
        with self.store.lock:
            self.repository.set_state(
                "imports",
                {
                    "jobs": JOBS.dump_python(self.store._jobs, mode="json"),
                    "claims": CLAIMS.dump_python(self.store._sources, mode="json"),
                    "attributes": {
                        key: value.model_dump(mode="json")
                        for key, value in self.store._attributes.items()
                    },
                    "counter": self.store._counter,
                },
            )

    @contextmanager
    def _admission_transaction(self):
        with self.store.lock:
            counter = self.store._counter
            maps = (
                (self.store._jobs, self.store._jobs.copy()),
                (self.store._keys, self.store._keys.copy()),
                (self.store._sources, self.store._sources.copy()),
                (self.store._attributes, self.store._attributes.copy()),
            )
            try:
                with super()._admission_transaction():
                    yield
                    self.checkpoint()
            except BaseException:
                self.store._counter = counter
                for live, previous in maps:
                    live.clear()
                    live.update(previous)
                raise

    def retry(self, *args, **kwargs):
        with self.store.lock:
            value = super().retry(*args, **kwargs)
            self.checkpoint()
            return value

    def process(self, job_id):
        try:
            return super().process(job_id)
        finally:
            self.checkpoint()

    def resume(self):
        self.start_workers(max_workers=1)
        for job in self.store.snapshot().values():
            if job.status == dto.ImportStatus.QUEUED:
                self.schedule(job.id)
