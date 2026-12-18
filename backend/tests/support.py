"""
Shared test helpers (not tests; pytest does not collect this module).

Builders for the fakes many test files need: a mocked runtime, a
conversational agent that records the SubTask it receives, a wiki agent
and an EpisodeRecord. Import them with ``from tests.support import ...``;
never import helpers from another test file.
"""

import time
from pathlib import Path
from unittest.mock import MagicMock

from localist.controller_agent import AgentResult, SubTask, TaskStatus
from localist.memory_manager import EpisodeRecord

# Fixed roots, so a test's own folder depth never matters.
BACKEND_ROOT = Path(__file__).resolve().parent.parent   # backend/
REPO_ROOT = BACKEND_ROOT.parent                          # the repository root


def make_runtime(infer_return: str = "Test answer.", embed_return=None):
    """MagicMock runtime: infer() returns infer_return, embed() a 768-dim zero vector."""
    rt = MagicMock()
    rt.infer.return_value = infer_return
    rt.embed.return_value = embed_return or ([0.0] * 768)
    return rt


def make_conv_agent(answer: str = "Test answer."):
    """Conversational agent that captures the SubTask it receives."""
    return make_conv_agent_with_answers([answer])


def make_conv_agent_with_answers(answers: list[str]):
    """
    Conversational agent that returns each string in `answers` in turn (the
    last one repeats if called more times than len(answers)), capturing
    every SubTask it receives in ``agent._received``. Used to simulate an
    empty first completion followed by a real one on retry.
    """
    received: list[SubTask] = []
    call_count = {"n": 0}

    agent = MagicMock()
    agent.name = "conversational_agent"
    agent.can_handle.return_value = True

    def run(subtask):
        received.append(subtask)
        idx = min(call_count["n"], len(answers) - 1)
        call_count["n"] += 1
        return AgentResult(
            subtask_id = subtask.subtask_id,
            agent_name = "conversational_agent",
            status     = TaskStatus.COMPLETE,
            output     = {"answer": answers[idx], "sources": [], "grounded": False},
        )
    agent.run.side_effect = run
    agent._received = received
    return agent


def make_wiki_agent():
    """Wiki agent whose run() reports a completed ingest with no new pages."""
    agent = MagicMock()
    agent.name = "wiki_agent"
    agent.can_handle.return_value = True
    agent.run.return_value = AgentResult(
        subtask_id = "wiki-0",
        agent_name = "wiki_agent",
        status     = TaskStatus.COMPLETE,
        output     = {"new_pages": [], "applied": False},
    )
    return agent


def make_episode(id_, episode_type, content, confidence=0.9, status="active"):
    """An active, model-extracted EpisodeRecord with fixed filler fields."""
    return EpisodeRecord(
        id=id_, episode_type=episode_type, subject="s", content=content,
        confidence=confidence, source="model_extracted", task_id=None,
        conversation_id=None, project_context="general", status=status,
        created_at=time.time(), last_accessed=None,
    )
