"""Interview transcription — Phase 2. Scaffold only.

Self-hosted on the box (faster-whisper + pyannote diarisation). No audio leaves
the host. Test against real Interfile recordings (SA English + code-switching)
before relying on it. The panel can always correct the transcript.
"""
from __future__ import annotations

import uuid

from app import audit
from app.documents import Document, get_object, put_object
from workers.common import db_session


async def transcribe_interview(ctx, document_id: str, round_no: int) -> dict:
    with db_session() as db:
        audio_doc = db.get(Document, uuid.UUID(document_id))
        _audio = get_object(audio_doc.storage_key)

        # STUB:
        #   segments = faster_whisper.transcribe(audio, language=None)  # auto-detect
        #   turns = pyannote diarisation -> speaker labels
        #   transcript = merge(segments, turns)  ->  "[Speaker 1] ...\n[Speaker 2] ..."
        transcript_text = _transcribe(_audio)  # STUB

        key = audio_doc.storage_key.rsplit(".", 1)[0] + ".transcript.txt"
        put_object(key, transcript_text.encode(), "text/plain")
        t_doc = Document(
            requisition_id=audio_doc.requisition_id,
            candidate_id=audio_doc.candidate_id,
            doc_type=f"transcript_r{round_no}",
            filename=key.split("/")[-1],
            storage_key=key,
            ingest_status="ok",
            retention_class="unsuccessful_candidate_documents",
        )
        db.add(t_doc)
        db.flush()
        audit.record(db, action="transcribe.done", entity_type="document", entity_id=t_doc.id,
                     detail=f"round {round_no}; audio retained until transcript verified")
        # NOTE: retention rule 'interview_audio' deletes the audio once a human
        # marks the transcript verified — not here.
    return {"transcript_document_id": str(t_doc.id)}


def _transcribe(audio: bytes) -> str:
    raise NotImplementedError("wire faster-whisper + diarisation")
