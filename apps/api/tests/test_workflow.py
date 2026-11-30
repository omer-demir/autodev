from copy import deepcopy
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app.config import get_settings
from app.database import create_db_and_tables, engine
from app.models import Event, Project, Sandbox, Task, TaskArtifact, TaskStatus
from app.providers import Decision
from app.runtime_supervision import LocalRuntimeSupervisor
from app.workflow import (
    _commit_subject,
    _collect_changes,
    _pull_request_body,
    _run_executable_workflow,
    _save_artifact,
    cleanup_sandbox,
    run_task,
)
from app.workflow_supervisor import WorkflowSupervisor


@pytest.fixture(autouse=True)
def initialize_database():
    create_db_and_tables()


@pytest.mark.asyncio
async def test_pull_request_body_uses_model_output_without_request_or_file_sections():
    task = Task(
        id="TASK-PR-BODY",
        project_id=1,
        title="Improve publication",
        description="Do not copy this chat message into the pull request.",
        workflow_id="implementation",
        agent_id="did:local:developer",
        created_by="requester@example.com",
    )

    with patch(
        "app.workflow.generate_text",
        new=AsyncMock(return_value=(
            "## Summary\nImplement concise pull request metadata.\n\n"
            "## Changed files\nThis section is removed.\n\n"
            "## Message\nThis section is removed too.\n\n"
            "## Validation\nFour tests passed."
        )),
    ) as generate:
        body = await _pull_request_body(
            task,
            {
                "changes": {
                    "files": [{
                        "path": "src/publish.py",
                        "status": "modified",
                        "additions": 12,
                        "deletions": 3,
                    }],
                    "diff": "diff --git a/src/publish.py b/src/publish.py",
                },
                "tests": {"passed": 4, "failed": 0, "skipped": 0},
                "security": {"high": 0, "medium": 0, "low": 1},
            },
        )

    assert body == (
        "## Summary\nImplement concise pull request metadata.\n\n"
        "## Validation\nFour tests passed."
    )
    prompt = generate.await_args.kwargs["prompt"]
    assert task.description not in prompt
    assert "src/publish.py" in prompt
    assert "## Changed files" not in body
    assert "## Message" not in body


def test_collect_changes_records_individual_file_patches(tmp_path):
    workspace = tmp_path / "repo"
    workspace.mkdir()

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(workspace), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    git("init", "--quiet")
    git("config", "user.name", "AutoDev Test")
    git("config", "user.email", "test@example.com")
    first = workspace / "first.txt"
    second = workspace / "second.txt"
    first.write_text("before\n", encoding="utf-8")
    second.write_text("second\n", encoding="utf-8")
    git("add", "first.txt", "second.txt")
    git("commit", "--quiet", "-m", "initial")
    first.write_text("after\n", encoding="utf-8")
    new_file = workspace / "new.txt"
    new_file.write_text("new content\n", encoding="utf-8")

    changes = _collect_changes(workspace)
    patches = {item["path"]: item["patch"] for item in changes["files"]}

    assert set(patches) == {"first.txt", "new.txt"}
    assert "after" in patches["first.txt"]
    assert "new content" in patches["new.txt"]
    assert "second.txt" not in patches["first.txt"]
    assert changes["files"][0]["additions"] == 1


@pytest.mark.asyncio
async def test_commit_subject_is_generated_from_diff_not_task_text():
    task = Task(
        id="TASK-COMMIT-SUBJECT",
        project_id=1,
        title="Please make these changes in the repository",
        description="This is a long conversational task request.",
    )
    with patch(
        "app.workflow.generate_text",
        new=AsyncMock(return_value="fix: summarize the actual change\nExtra text"),
    ) as generate:
        subject = await _commit_subject(task, "diff --git a/src/a.py b/src/a.py")

    assert subject == "fix: summarize the actual change"
    prompt = generate.await_args.kwargs["prompt"]
    assert task.title not in prompt
    assert task.description not in prompt
    assert "diff --git a/src/a.py b/src/a.py" in json.loads(prompt)["diff"]


@pytest.mark.asyncio
async def test_save_artifact_publishes_realtime_update():
    suffix = uuid4().hex
    task_id = f"TASK-ARTIFACT-{suffix}"
    with Session(engine) as session:
        project = Project(
            name=f"Artifact {suffix}",
            repository_path=f"/tmp/artifact-{suffix}",
            source_type="empty",
        )
        session.add(project)
        session.commit()
        session.refresh(project)
        session.add(Task(
            id=task_id,
            project_id=project.id,
            title="Live artifacts",
            description="Publish artifact updates",
            organization_id="local",
        ))
        session.commit()

        with (
            patch("app.workflow.evidence_provider.write"),
            patch(
                "app.workflow.event_hub.publish", new=AsyncMock()
            ) as publish,
        ):
            await _save_artifact(
                session,
                task_id,
                "plan",
                {"requirements": [], "steps": [], "acceptance": []},
            )

        artifact = session.exec(select(TaskArtifact).where(
            TaskArtifact.task_id == task_id,
            TaskArtifact.kind == "plan",
        )).one()
        assert artifact.content["steps"] == []
        publish.assert_awaited_once_with({
            "event": "artifact.updated",
            "task_id": task_id,
            "organization_id": "local",
            "kind": "plan",
        })


@pytest.mark.asyncio
async def test_cleanup_sandbox_removes_container_but_preserves_workspace(tmp_path):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    marker = workspace / "committed-change.txt"
    marker.write_text("preserved", encoding="utf-8")
    suffix = uuid4().hex
    sandbox = Sandbox(
        id=f"SBX-CLEANUP-SUCCESS-{suffix}",
        task_id=f"TASK-CLEANUP-SUCCESS-{suffix}",
        container_id="container-success",
        host_workspace=str(workspace),
    )
    with Session(engine) as session:
        project = Project(
            name=f"cleanup-{suffix}", repository_path=str(workspace))
        session.add(project)
        session.commit()
        session.refresh(project)
        assert project.id is not None
        session.add(Task(
            id=sandbox.task_id, project_id=project.id,
            title="Cleanup test", description="Verify sandbox cleanup",
        ))
        session.add(sandbox)
        session.commit()
        with patch("app.workflow.sandbox_provider.kill", new=AsyncMock()) as kill:
            assert await cleanup_sandbox(session, sandbox.task_id, "test completion")
            assert await cleanup_sandbox(session, sandbox.task_id, "duplicate cleanup")

        kill.assert_awaited_once_with("container-success")
        session.refresh(sandbox)
        assert sandbox.status == "KILLED"
        assert marker.read_text(encoding="utf-8") == "preserved"
        events = session.exec(
            select(Event).where(
                Event.task_id == sandbox.task_id,
                Event.type == "sandbox.killed",
            )
        ).all()
        assert len(events) == 1


@pytest.mark.asyncio
async def test_cleanup_failure_is_recorded_without_changing_status():
    suffix = uuid4().hex
    sandbox = Sandbox(
        id=f"SBX-CLEANUP-FAILURE-{suffix}",
        task_id=f"TASK-CLEANUP-FAILURE-{suffix}",
        container_id="container-failure",
    )
    with Session(engine) as session:
        project = Project(
            name=f"cleanup-{suffix}", repository_path="/tmp/cleanup")
        session.add(project)
        session.commit()
        session.refresh(project)
        assert project.id is not None
        session.add(Task(
            id=sandbox.task_id, project_id=project.id,
            title="Cleanup failure test", description="Verify cleanup failure evidence",
        ))
        session.add(sandbox)
        session.commit()
        with patch(
            "app.workflow.sandbox_provider.kill",
            new=AsyncMock(side_effect=RuntimeError("daemon unavailable")),
        ):
            assert not await cleanup_sandbox(session, sandbox.task_id, "failed task")

        session.refresh(sandbox)
        assert sandbox.status == "READY"
        event = session.exec(
            select(Event).where(
                Event.task_id == sandbox.task_id,
                Event.type == "sandbox.cleanup_failed",
            )
        ).one()
        assert "daemon unavailable" in event.detail


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", [
    {},
    {
        "image": "agent:local",
        "network_mode": "bridge",
        "workspace_access": "read-only",
        "pool_profile": "custom-pool",
        "variables": {"AGENT_MODE": "review"},
    },
], ids=["default-environment", "custom-environment"])
@pytest.mark.parametrize(
    "mode,selected_agents,has_changes,expected_status,completion_title",
    [
        ("assessment", [], False, TaskStatus.DONE, "Assessment completed"),
        ("assessment", [], True, TaskStatus.DONE, "Assessment completed"),
        ("assessment", ["did:local:developer"], False, TaskStatus.DONE, "Assessment completed"),
        ("change", ["did:local:developer"], False, TaskStatus.DONE, "Chat completed"),
        ("change", [], False, TaskStatus.FAILED, None),
        ("change", [], True, TaskStatus.AWAITING_APPROVAL, None),
        ("change", ["did:local:developer"], True, TaskStatus.AWAITING_APPROVAL, None),
    ],
)
async def test_run_task_preserves_completion_and_evidence(
    tmp_path, environment, mode, selected_agents, has_changes, expected_status,
    completion_title,
):
    task_id = f"TASK-COMPLETION-{uuid4().hex}"
    workspace = tmp_path / "repo"
    workspace.mkdir()
    summary = "Completed the requested work"
    research_tools = [
        "list_files", "search_text", "read_file", "read_repository_file", "read_file",
    ]

    async def run_agent(_runtime, **kwargs):
        for tool in [*research_tools, "write_file"]:
            await kwargs["callback"](
                "tool.completed", tool, f"Result from {tool}", "info", {},
            )
        return summary

    with Session(engine) as session:
        project = Project(name=task_id, repository_path=str(workspace))
        session.add(project)
        session.commit()
        session.refresh(project)
        session.add(Task(
            id=task_id,
            project_id=project.id,
            title="Completion test",
            description="Preserve task completion behavior",
            mode=mode,
            selected_agents=selected_agents,
        ))
        session.commit()

    with (
        patch("app.workflow.get_definition", return_value={"data": {
            "environment": environment,
        }}),
        patch(
            "app.workflow.agent_identity_service.verify",
            return_value=SimpleNamespace(did="did:verified:developer"),
        ),
        patch("app.workflow.materialize_repository", new=AsyncMock(return_value=workspace)),
        patch("app.workflow.workspace_snapshots.latest", return_value=None),
        patch("app.workflow.workspace_snapshots.restore_latest", new=AsyncMock(return_value=None)),
        patch("app.workflow.workspace_snapshots.checkpoint", new=AsyncMock(
            return_value=SimpleNamespace(id="revision-1", digest="digest-1"),
        )),
        patch(
            "app.workflow.workflow_supervisor",
            new=WorkflowSupervisor(LocalRuntimeSupervisor()),
        ),
        patch("app.workflow.AgentRuntime.run", new=run_agent),
        patch("app.workflow._collect_changes", return_value={
            "files": [{"path": "changed.py"}] if has_changes else [],
            "diff": "",
            "status": "",
        }),
        patch("app.workflow._run_security", new=AsyncMock(return_value={
            "high": 0, "medium": 0, "low": 0, "scanners": {},
        })),
        patch("app.workflow.sandbox_provider.create", new=AsyncMock(return_value={
            "container_id": "test-container",
            "status": "READY",
            "workspace": "/workspace",
            "network_policy": "none",
            "image": "agent:local",
        })) as create,
        patch("app.workflow.sandbox_provider.kill", new=AsyncMock()),
        patch("app.workflow.governance.evaluate", new=AsyncMock(return_value=SimpleNamespace(
            decision=Decision.REQUIRE_APPROVAL,
        ))) as evaluate,
        patch("app.workflow.evidence_provider.write") as write_evidence,
    ):
        await run_task(task_id)

    request = create.await_args.args[0]
    assert request == {
        "name": f"agentic-sdlc-{task_id.lower()}",
        "workspace": str(workspace),
        "image": environment.get("image"),
        "network_mode": environment.get("network_mode", "none"),
        "workspace_access": environment.get("workspace_access", "read-write"),
        "pool_profile": environment.get(
            "pool_profile", get_settings().azure_session_pool_profile
        ),
        "environment": environment.get("variables", {}),
    }
    with Session(engine) as session:
        task = session.get(Task, task_id)
        assert task is not None
        assert task.status == expected_status
        assert (task.phase, task.progress) == {
            TaskStatus.DONE: ("Done", 100),
            TaskStatus.FAILED: ("Failed", 88),
            TaskStatus.AWAITING_APPROVAL: ("Approval", 95),
        }[expected_status]
        events = session.exec(
            select(Event).where(Event.task_id == task_id).order_by(Event.id)
        ).all()
        completed = [event for event in events if event.type == "task.completed"]
        if completion_title:
            assert len(completed) == 1
            assert completed[0].title == completion_title
            assert completed[0].detail == (
                "Read-only assessment completed; no repository change or commit was required"
                if mode == "assessment" else summary
            )
            evaluate.assert_not_awaited()
            write_evidence.assert_any_call(task_id, "result", {
                "status": "DONE", "task_id": task_id, "mode": mode,
                "workspace": str(workspace), "summary": summary,
            })
        else:
            assert not completed
            evaluate.assert_awaited_once()
            if expected_status == TaskStatus.FAILED:
                failure = next(event for event in events if event.type == "task.failed")
                assert failure.detail == (
                    "The change task completed without modifying the repository. "
                    "Use assessment mode for read-only reviews."
                )
        research = session.exec(select(TaskArtifact).where(
            TaskArtifact.task_id == task_id,
            TaskArtifact.kind == "rpi-research",
        )).one().content
        assert research == {
            "tools": [
                {"tool": tool, "detail": f"Result from {tool}"}
                for tool in research_tools
            ],
            "evidence_count": len(research_tools),
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("stage_environment", [
    {},
    {
        "image": "implementation:local",
        "workspace_access": "read-write",
        "network_mode": "bridge",
        "pool_profile": "implementation-pool",
        "variables": {"AGENT_MODE": "implementation"},
    },
], ids=["default-environment", "custom-environment"])
async def test_executable_workflow_hands_off_artifacts_and_uses_stage_sandbox(
    stage_environment,
):
    task = SimpleNamespace(
        id="TASK-STAGES",
        workflow_id="delivery",
        organization_id="local",
        agent_id="did:local:researcher",
        title="Deliver feature",
        description="Research and implement the feature",
        mode="change",
        verbose_logging=False,
    )
    workflow = {
        "version": "1.0.0",
        "orchestration": {"mode": "sequential", "max_parallel": 1},
        "stages": [
            {
                "id": "research",
                "agent": "did:local:researcher",
                "responsibility": "Research.",
                "inputs": ["request", "workspace"],
                "outputs": ["research-output"],
            },
            {
                "id": "implement",
                "agent": "did:local:implementer",
                "responsibility": "Implement.",
                "inputs": ["request", "research-output", "workspace"],
                "outputs": ["implementation-output"],
            },
        ],
    }
    definitions = {
        "researcher": {
            "capabilities": ["repository.read"],
            "environment": {"workspace_access": "read-only", "network_mode": "none"},
        },
        "implementer": {
            "capabilities": ["repository.read", "repository.write"],
            "environment": stage_environment,
        },
    }
    saved_artifacts: dict[str, dict] = {}
    workflow_run_history: list[dict] = []
    runtime_calls: list[dict] = []

    async def run_agent(_runtime, **kwargs):
        runtime_calls.append(kwargs)
        return f"completed {kwargs['stage_context']['stage_id']}"

    async def save_artifact(_session, _task_id, kind, content):
        saved_artifacts[kind] = deepcopy(content)
        if kind == "workflow-run":
            workflow_run_history.append(deepcopy(content))

    with (
        patch("app.workflow.get_definition", side_effect=lambda kind, identifier: {
            "data": definitions[identifier]
        }),
        patch(
            "app.workflow.agent_identity_service.verify",
            return_value=SimpleNamespace(did="did:verified:agent"),
        ),
        patch("app.workflow.AgentRuntime.run", new=run_agent),
        patch("app.workflow.record_event", new=AsyncMock()),
        patch("app.workflow._save_artifact", new=save_artifact),
        patch("app.workflow._collect_changes", return_value={
            "files": [], "diff": "", "status": "",
        }),
        patch(
            "app.workflow.sandbox_provider.create",
            new=AsyncMock(
                return_value={"container_id": "implementation-container"}),
        ) as create,
        patch("app.workflow.sandbox_provider.kill", new=AsyncMock()) as kill,
    ):
        summary = await _run_executable_workflow(
            session=MagicMock(),
            task=task,
            workflow=workflow,
            workspace=Path("/tmp/workspace"),
            container_id="research-container",
            model_name="auto",
            callback=AsyncMock(),
            steering=[],
            session_context=[],
            steering_provider=AsyncMock(return_value=[]),
            model_recovery=AsyncMock(),
        )

    assert summary == "completed implement"
    assert runtime_calls[0]["container_id"] == "research-container"
    assert runtime_calls[1]["container_id"] == "implementation-container"
    assert runtime_calls[1]["stage_context"]["input_artifacts"] == {
        "research-output": saved_artifacts["research-output"]
    }
    create.assert_awaited_once()
    assert create.await_args.args[0] == {
        "name": "agentic-sdlc-task-stages-implement",
        "workspace": "/tmp/workspace",
        "image": stage_environment.get("image"),
        "network_mode": stage_environment.get("network_mode", "none"),
        "workspace_access": stage_environment.get("workspace_access", "read-write"),
        "pool_profile": stage_environment.get(
            "pool_profile", get_settings().azure_session_pool_profile
        ),
        "environment": stage_environment.get("variables", {}),
    }
    kill.assert_awaited_once_with("implementation-container")
    assert saved_artifacts["workflow-run"]["status"] == "completed"
    assert any(
        state["stages"].get("research", {}).get("status") == "running"
        and state["stages"]["research"]["agent_id"] == "did:local:researcher"
        and state["stages"]["research"]["responsibility"] == "Research."
        for state in workflow_run_history
    )
    assert saved_artifacts["workflow-run"]["stages"]["implement"]["status"] == (
        "completed"
    )
