"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { useMonaco } from "@monaco-editor/react";
import type { DiffEditorProps } from "@monaco-editor/react";
import {
  Activity,
  ArrowLeft,
  Bot,
  Box,
  Check,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Circle,
  Clock3,
  Code2,
  FileCode2,
  FileText,
  Fingerprint,
  GitBranch,
  GitPullRequest,
  ListChecks,
  LockKeyhole,
  MessageSquare,
  MonitorUp,
  OctagonX,
  Play,
  Send,
  ShieldCheck,
  TerminalSquare,
  TestTube2,
  XCircle,
} from "lucide-react";
import { Shell } from "@/components/shell";
import { SessionObservabilityReport } from "@/components/agent-telemetry";
import { ChangedFilesExplorer } from "@/components/changed-files-explorer";
import { SandboxTerminal } from "@/components/sandbox-terminal";
import {
  enrichDeniedToolEvents,
  ToolDecisionDetails,
} from "@/components/tool-decision-details";
import { api, API_URL, describeApiError } from "@/lib/api";
import type {
  RuntimeStatus,
  TaskDetail,
  TaskObservability,
  TimelineEvent,
  WorkflowPhase,
} from "@/lib/types";
import { useLiveEvents } from "@/hooks/use-live-events";

const DiffEditor = dynamic<DiffEditorProps>(
  () => import("@monaco-editor/react").then((m) => m.DiffEditor),
  { ssr: false },
);
const tabs = [
  "Overview",
  "Chat",
  "Observability",
  "Model log",
  "Plan",
  "Changes",
  "Terminal",
  "Tests",
  "Security",
  "Governance",
  "Timeline",
  "Evidence",
] as const;
type Tab = (typeof tabs)[number];

export default function TaskWorkspace() {
  const { id } = useParams<{ id: string }>();
  const monaco = useMonaco();
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [observability, setObservability] = useState<TaskObservability | null>(
    null,
  );
  const [runtime, setRuntime] = useState<RuntimeStatus | null>(null);
  const [tab, setTab] = useState<Tab>("Overview");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const loadPending = useRef<Promise<void> | null>(null);
  const loadGeneration = useRef(0);
  const load = useCallback(
    (force = false) => {
      if (loadPending.current && !force) return loadPending.current;
      const generation = ++loadGeneration.current;
      const pending = Promise.all([api.task(id), api.taskObservability(id)])
        .then(([value, report]) => {
          if (generation !== loadGeneration.current) return;
          setDetail(value);
          setObservability(report);
          setError("");
        })
        .catch(() => {
          if (generation === loadGeneration.current)
            setError("Unable to reach the control plane.");
        })
        .finally(() => {
          if (loadPending.current === pending) loadPending.current = null;
        });
      loadPending.current = pending;
      return pending;
    },
    [id],
  );
  useEffect(() => {
    void load();
    void api.runtime().then(setRuntime);
  }, [load]);
  useEffect(() => {
    const original = `inmemory://autodev/tasks/${encodeURIComponent(id)}/changes-original.diff`;
    const modified = `inmemory://autodev/tasks/${encodeURIComponent(id)}/changes-modified.diff`;
    return () => {
      window.setTimeout(() => {
        monaco?.editor.getModel(monaco.Uri.parse(original))?.dispose();
        monaco?.editor.getModel(monaco.Uri.parse(modified))?.dispose();
      }, 0);
    };
  }, [id, monaco]);
  useLiveEvents(load, id);
  async function action(fn: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await fn();
      await load(true);
    } catch (cause) {
      setError(describeApiError(cause));
    } finally {
      setBusy(false);
    }
  }
  async function openEditor() {
    const result = await api.openEditor(id);
    if (result.url) window.open(result.url, "_blank", "noopener,noreferrer");
  }

  if (!detail)
    return (
      <Shell>
        <div className="grid min-h-[70vh] place-items-center">
          <div className="text-center">
            <Activity className="mx-auto size-5 animate-pulse text-teal-300" />
            <p className="mt-3 text-sm text-slate-500">
              {error || "Loading task workspace…"}
            </p>
          </div>
        </div>
      </Shell>
    );
  const { task, project, approval, sandbox } = detail;
  return (
    <Shell>
      <div className="mx-auto max-w-[1500px] p-4 lg:p-7">
        <Link
          href="/"
          className="mb-4 inline-flex items-center gap-2 text-xs text-slate-500 hover:text-teal-300"
        >
          <ArrowLeft className="size-3.5" /> Dashboard
        </Link>
        <section className="rounded-xl border border-white/[.07] bg-[#0d121b]/90 p-5">
          <div className="flex flex-col justify-between gap-4 xl:flex-row xl:items-start">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-xs text-teal-300">
                  {task.id}
                </span>
                <StatusBadge status={task.status} />
                <span className="text-xs text-slate-600">{project.name}</span>
              </div>
              <h1 className="mt-2 text-2xl font-semibold tracking-tight">
                {task.title}
              </h1>
              <p className="mt-2 max-w-3xl text-sm text-slate-500">
                {task.description}
              </p>
              <div className="mt-3 flex flex-wrap gap-4 text-xs text-slate-600">
                <span className="flex items-center gap-1.5">
                  <GitBranch className="size-3.5" />
                  {task.branch}
                </span>
                <span className="flex items-center gap-1.5">
                  <Bot className="size-3.5" />
                  Workflow owner · {task.agent_id}
                </span>
                {sandbox && (
                  <span className="flex items-center gap-1.5 text-emerald-400">
                    <Box className="size-3.5" />
                    {sandbox.id} · {sandbox.status}
                  </span>
                )}
              </div>
            </div>
            <div className="flex flex-wrap gap-2">
              {sandbox?.host_workspace && (
                <button
                  disabled={busy}
                  onClick={openEditor}
                  className="flex items-center gap-2 rounded-lg border border-white/[.09] bg-white/[.03] px-3 py-2 text-xs text-slate-300 hover:border-teal-300/30"
                >
                  <MonitorUp className="size-4" /> Open in VS Code
                </button>
              )}
              {["DRAFT", "FAILED"].includes(task.status) && (
                <select
                  disabled={busy}
                  value={task.mode}
                  onChange={(event) =>
                    action(() =>
                      api.updateTaskMode(
                        task.id,
                        event.target.value as "change" | "assessment",
                      ),
                    )
                  }
                  className="rounded-lg border border-white/[.09] bg-black/20 px-3 py-2 text-xs"
                >
                  <option value="change">Change repository</option>
                  <option value="assessment">Read-only assessment</option>
                </select>
              )}
              {["DRAFT", "FAILED"].includes(task.status) && (
                <button
                  disabled={busy}
                  onClick={() => action(() => api.runTask(task.id))}
                  className="flex items-center gap-2 rounded-lg bg-teal-300 px-4 py-2 text-sm font-semibold text-slate-950"
                >
                  <Play className="size-4 fill-current" />{" "}
                  {task.status === "FAILED" ? "Retry task" : "Run task"}
                </button>
              )}
              {task.status !== "CANCELLED" && (
                <button
                  disabled={busy}
                  onClick={() => action(() => api.cancelTask(task.id))}
                  className="flex items-center gap-2 rounded-lg border border-red-400/20 bg-red-400/5 px-3 py-2 text-xs text-red-300 hover:bg-red-400/10"
                >
                  <OctagonX className="size-4" /> Kill task
                </button>
              )}
            </div>
          </div>
          {error && (
            <div
              role="alert"
              className="mt-4 border border-red-400/20 bg-red-400/5 px-3 py-2 text-xs text-red-200"
            >
              {error}
            </div>
          )}
          <PhaseTrack detail={detail} />
          <WorkflowActivity detail={detail} />
          {["DONE", "FAILED", "CANCELLED"].includes(task.status) && (
            <CompletionActions
              taskId={task.id}
              status={task.status}
              initialBranch={task.branch}
              busy={busy}
              run={action}
            />
          )}
        </section>
        <div className="mt-5 overflow-x-auto border-b border-white/[.07]">
          <div className="flex min-w-max gap-1">
            {tabs.map((item) => (
              <button
                key={item}
                onClick={() => setTab(item)}
                className={`border-b-2 px-3 py-3 text-xs font-medium ${tab === item ? "border-teal-300 text-teal-200" : "border-transparent text-slate-500 hover:text-slate-200"}`}
              >
                {item}
              </button>
            ))}
          </div>
        </div>
        <div className="mt-5">
          <TabContent
            tab={tab}
            detail={detail}
            observability={observability}
            setTab={setTab}
            refresh={load}
          />
        </div>
      </div>
      {approval && (
        <ApprovalDialog
          detail={detail}
          busy={busy}
          approve={() =>
            action(async () => {
              await api.approve(approval.id);
              setDetail((current) =>
                current ? { ...current, approval: null } : current,
              );
            })
          }
          deny={() =>
            action(async () => {
              await api.deny(approval.id);
              setDetail((current) =>
                current ? { ...current, approval: null } : current,
              );
            })
          }
        />
      )}
      {detail.model_recovery && (
        <ModelRecoveryDialog
          recovery={detail.model_recovery}
          runtime={runtime}
          busy={busy}
          resolve={(decision, model) =>
            action(() => api.resolveModelRecovery(task.id, decision, model))
          }
        />
      )}
    </Shell>
  );
}

function StatusBadge({ status }: { status: string }) {
  const warning = status === "AWAITING_APPROVAL";
  const done = status === "DONE";
  return (
    <span
      className={`rounded-full border px-2 py-1 text-[10px] font-semibold ${warning ? "border-amber-400/20 bg-amber-400/10 text-amber-300" : done ? "border-emerald-400/20 bg-emerald-400/10 text-emerald-300" : "border-blue-400/20 bg-blue-400/10 text-blue-300"}`}
    >
      {status.replaceAll("_", " ")}
    </span>
  );
}
function displayPhases(detail: TaskDetail): WorkflowPhase[] {
  const selected =
    detail.artifacts["workflow-definition"]?.definition.phases ?? [];
  const custom = selected.filter(
    (phase) =>
      ![
        "SECURITY",
        "REVIEW",
        "AWAITING_APPROVAL",
        "DONE",
        "FAILED",
        "CANCELLED",
        "AWAITING_MODEL",
      ].includes(phase.status),
  );
  const common: WorkflowPhase[] = [
    { id: "security", status: "SECURITY", label: "Security", progress: 78 },
    { id: "review", status: "REVIEW", label: "Review", progress: 88 },
    ...(detail.task.mode === "change"
      ? [
          {
            id: "approval",
            status: "AWAITING_APPROVAL" as const,
            label: "Approval",
            progress: 95,
          },
        ]
      : []),
    { id: "done", status: "DONE", label: "Done", progress: 100 },
  ];
  return custom.length ? [...custom, ...common] : common;
}
function PhaseTrack({ detail }: { detail: TaskDetail }) {
  const phases = displayPhases(detail);
  const progress = detail.task.progress;
  const currentIndex =
    detail.task.status === "DONE"
      ? phases.length - 1
      : Math.max(
          0,
          phases.findLastIndex(
            (phase) =>
              typeof phase.progress === "number" && phase.progress <= progress,
          ),
        );
  const workflow = detail.artifacts["workflow-definition"]?.definition;
  return (
    <div className="mt-6">
      <div className="mb-3 flex items-center justify-between text-[10px] text-slate-600">
        <span>{workflow?.name || detail.task.workflow_id}</span>
        <span>{phases.length} lifecycle steps</span>
      </div>
      <div className="overflow-x-auto pb-1">
        <div className="relative flex min-w-max justify-between gap-12 px-2">
          <span className="absolute left-4 right-4 top-2.5 h-px bg-white/[.07]" />
          {phases.map((phase, index) => {
            const reached = index <= currentIndex;
            const current =
              index === currentIndex &&
              !["DONE", "FAILED", "CANCELLED"].includes(detail.task.status);
            return (
              <div
                key={`${phase.id}-${phase.status}`}
                className="relative flex min-w-16 flex-col items-center gap-1.5 text-center"
              >
                <span
                  className={`z-10 grid size-5 place-items-center rounded-full border ${reached ? "border-teal-300/40 bg-teal-300 text-slate-950" : "border-white/10 bg-[#0a0e15] text-slate-700"} ${current ? "ring-4 ring-teal-300/10" : ""}`}
                >
                  {reached ? (
                    <Check className="size-3" />
                  ) : (
                    <Circle className="size-2" />
                  )}
                </span>
                <span
                  className={`text-[10px] ${reached ? "text-slate-300" : "text-slate-700"}`}
                >
                  {phase.label}
                </span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
function WorkflowActivity({ detail }: { detail: TaskDetail }) {
  const definition = detail.artifacts["workflow-definition"]?.definition;
  const run = detail.artifacts["workflow-run"];
  const active = Object.entries(run?.stages ?? {}).filter(
    ([, stage]) => stage.status === "running",
  );
  const failed = Object.entries(run?.stages ?? {}).filter(
    ([, stage]) => stage.status === "failed",
  );
  const visible = active.length ? active : failed.slice(-1);
  if (!visible.length)
    return (
      <div className="mt-4 flex flex-wrap items-center gap-2 rounded-lg border border-white/[.06] bg-black/15 px-3 py-2 text-xs">
        <span className="text-slate-600">Current step</span>
        <span className="text-slate-300">{detail.task.phase}</span>
        <span className="text-slate-700">·</span>
        <span className="text-slate-500">
          {run?.status === "completed"
            ? "Deterministic control plane"
            : detail.task.agent_id}
        </span>
      </div>
    );
  return (
    <div className="mt-4 space-y-2">
      {visible.map(([stageId, stage]) => {
        const declared = definition?.stages?.find(
          (item) => item.id === stageId,
        );
        return (
          <div
            key={stageId}
            className={`rounded-lg border px-3 py-2.5 text-xs ${stage.status === "failed" ? "border-red-400/20 bg-red-400/[.04]" : "border-teal-300/15 bg-teal-300/[.03]"}`}
          >
            <div className="flex flex-wrap items-center gap-2">
              <span
                className={
                  stage.status === "failed" ? "text-red-300" : "text-teal-300"
                }
              >
                {stage.status === "failed" ? "Failed step" : "Active step"}
              </span>
              <span className="font-medium text-slate-200">{stageId}</span>
              <span className="text-slate-700">·</span>
              <span className="flex items-center gap-1 text-slate-400">
                <Bot className="size-3.5" />
                {stage.agent_id}
              </span>
            </div>
            <p className="mt-1.5 text-[11px] leading-5 text-slate-500">
              {stage.responsibility || declared?.responsibility}
              {stage.error ? ` — ${stage.error}` : ""}
            </p>
          </div>
        );
      })}
    </div>
  );
}

function CompletionActions({
  taskId,
  status,
  initialBranch,
  busy,
  run,
}: {
  taskId: string;
  status: string;
  initialBranch: string;
  busy: boolean;
  run: (work: () => Promise<unknown>) => Promise<void>;
}) {
  const [followUp, setFollowUp] = useState("");
  const [branch, setBranch] = useState(initialBranch);
  const [pullRequest, setPullRequest] = useState(true);
  return (
    <div className="mt-7 grid gap-4 border-t border-white/[.07] pt-5 lg:grid-cols-2">
      <div>
        <p className="text-xs font-medium">Continue persisted session</p>
        <div className="mt-2 flex gap-2">
          <input
            value={followUp}
            onChange={(event) => setFollowUp(event.target.value)}
            placeholder="Describe the follow-up"
            className="min-w-0 flex-1 border border-white/[.08] bg-black/20 px-3 py-2 text-xs outline-none focus:border-teal-300/40"
          />
          <button
            disabled={busy || !followUp.trim()}
            onClick={() =>
              void run(async () => {
                await api.continueSession(taskId, followUp.trim());
                setFollowUp("");
              })
            }
            className="inline-flex items-center gap-2 bg-teal-300 px-3 py-2 text-xs font-semibold text-slate-950 disabled:opacity-40"
          >
            <Play className="size-3.5" />
            Continue
          </button>
        </div>
      </div>
      <div>
        <p className="text-xs font-medium">Publish governed change</p>
        <div className="mt-2 flex flex-wrap gap-2">
          <input
            value={branch}
            onChange={(event) => setBranch(event.target.value)}
            className="min-w-40 flex-1 border border-white/[.08] bg-black/20 px-3 py-2 font-mono text-xs outline-none focus:border-amber-300/40"
          />
          <label className="flex items-center gap-2 px-1 text-[11px] text-slate-500">
            <input
              type="checkbox"
              checked={pullRequest}
              onChange={(event) => setPullRequest(event.target.checked)}
            />
            PR
          </label>
          <button
            disabled={busy || status !== "DONE" || !branch.trim()}
            onClick={() =>
              void run(() =>
                api.publishTask(taskId, branch.trim(), pullRequest),
              )
            }
            className="inline-flex items-center gap-2 border border-amber-300/20 px-3 py-2 text-xs text-amber-200 disabled:opacity-40"
          >
            <GitPullRequest className="size-3.5" />
            {pullRequest ? "Open pull request" : "Publish branch"}
          </button>
        </div>
      </div>
    </div>
  );
}

function TabContent({
  tab,
  detail,
  observability,
  setTab,
  refresh,
}: {
  tab: Tab;
  detail: TaskDetail;
  observability: TaskObservability | null;
  setTab: (tab: Tab) => void;
  refresh: () => Promise<void>;
}) {
  if (tab === "Overview") return <Overview detail={detail} setTab={setTab} />;
  if (tab === "Chat") return <Chat detail={detail} refresh={refresh} />;
  if (tab === "Observability")
    return observability ? (
      <SessionObservabilityReport run={observability} />
    ) : (
      <Panel>
        <Empty text="Session observability is loading." />
      </Panel>
    );
  if (tab === "Model log") return <ModelLog detail={detail} />;
  if (tab === "Plan") return <Plan detail={detail} />;
  if (tab === "Changes")
    return (
      <Changes
        key={detail.artifacts.changes?.revision || "no-changes"}
        detail={detail}
      />
    );
  if (tab === "Terminal") return <TerminalPanel detail={detail} />;
  if (tab === "Tests") return <Tests detail={detail} />;
  if (tab === "Security") return <Security detail={detail} />;
  if (tab === "Governance") return <Governance events={detail.events} />;
  if (tab === "Timeline") return <TimelinePanel events={detail.events} />;
  return <Evidence taskId={detail.task.id} />;
}

const Panel = ({
  children,
  className = "",
}: {
  children: React.ReactNode;
  className?: string;
}) => (
  <section
    className={`rounded-xl border border-white/[.07] bg-[#0d121b]/90 ${className}`}
  >
    {children}
  </section>
);
const PanelTitle = ({
  icon: Icon,
  title,
  subtitle,
}: {
  icon: React.ComponentType<{ className?: string }>;
  title: string;
  subtitle?: string;
}) => (
  <div className="flex items-center gap-3 border-b border-white/[.06] px-5 py-4">
    <div className="rounded-lg bg-white/[.04] p-2">
      <Icon className="size-4 text-teal-300" />
    </div>
    <div>
      <h2 className="text-sm font-semibold">{title}</h2>
      {subtitle && (
        <p className="mt-0.5 text-[11px] text-slate-600">{subtitle}</p>
      )}
    </div>
  </div>
);

function Overview({
  detail,
  setTab,
}: {
  detail: TaskDetail;
  setTab: (tab: Tab) => void;
}) {
  const recent = detail.events.slice(-5).reverse();
  return (
    <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_480px]">
      <div className="grid min-w-0 gap-5 sm:grid-cols-2">
        <QuickCard
          icon={MessageSquare}
          title="Agent activity"
          value={
            detail.events.length
              ? detail.events.at(-1)?.title || "Active"
              : "Not started"
          }
          action="Open conversation"
          onClick={() => setTab("Chat")}
        />
        <QuickCard
          icon={Code2}
          title="Changes"
          value={`${detail.artifacts.changes?.file_count ?? 0} files changed`}
          action="Review diff"
          onClick={() => setTab("Changes")}
        />
        <QuickCard
          icon={TestTube2}
          title="Tests"
          value={
            detail.artifacts.tests
              ? `${detail.artifacts.tests.passed} passed`
              : "Waiting"
          }
          action="View test run"
          onClick={() => setTab("Tests")}
        />
        <QuickCard
          icon={ShieldCheck}
          title="Security"
          value={
            detail.artifacts.security
              ? `${detail.artifacts.security.high} high findings`
              : "Waiting"
          }
          action="Inspect scans"
          onClick={() => setTab("Security")}
        />
      </div>
      <Panel className="min-w-0">
        <PanelTitle
          icon={Activity}
          title="Live timeline"
          subtitle="Latest control-plane events"
        />
        <div className="p-5">
          <EventList events={recent} compact />
        </div>
      </Panel>
    </div>
  );
}
function QuickCard({
  icon: Icon,
  title,
  value,
  action,
  onClick,
}: {
  icon: React.ComponentType<{ className?: string }>;
  title: string;
  value: string;
  action: string;
  onClick: () => void;
}) {
  return (
    <button
      onClick={onClick}
      className="group rounded-xl border border-white/[.07] bg-[#0d121b]/90 p-5 text-left hover:border-teal-300/20"
    >
      <Icon className="size-5 text-slate-500 group-hover:text-teal-300" />
      <p className="mt-5 text-xs text-slate-600">{title}</p>
      <p className="mt-1 text-base font-medium">{value}</p>
      <p className="mt-5 flex items-center gap-1 text-xs text-teal-300">
        {action}
        <ChevronRight className="size-3" />
      </p>
    </button>
  );
}

function Chat({
  detail,
  refresh,
}: {
  detail: TaskDetail;
  refresh: () => Promise<void>;
}) {
  const [message, setMessage] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const active = ["INTAKE", "PLANNING", "IMPLEMENTATION"].includes(
    detail.task.status,
  );
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!message.trim() || !active) return;
    setSending(true);
    setError("");
    try {
      await api.steer(detail.task.id, message.trim());
      setMessage("");
      await refresh();
    } catch (cause) {
      setError(String(cause));
    } finally {
      setSending(false);
    }
  }
  return (
    <Panel className="mx-auto max-w-4xl">
      <PanelTitle
        icon={MessageSquare}
        title="Steer this session"
        subtitle="New instructions are injected between agent model turns"
      />
      {!active && (
        <div className="border-b border-amber-300/10 bg-amber-300/[.03] px-5 py-3 text-xs text-amber-200">
          The coding agent is not active. Start or retry the task before sending
          steering.
        </div>
      )}
      {error && (
        <div className="border-b border-red-300/10 bg-red-300/[.03] px-5 py-3 text-xs text-red-200">
          {error}
        </div>
      )}
      <div className="max-h-[540px] space-y-4 overflow-y-auto p-5">
        {detail.messages.length ? (
          detail.messages.map((item) => (
            <div
              key={item.id}
              className={`flex gap-3 ${item.role === "user" ? "justify-end" : ""}`}
            >
              <div
                className={`max-w-[85%] rounded-xl border px-4 py-3 ${item.role === "user" ? "border-blue-400/20 bg-blue-400/[.06]" : "border-white/[.06] bg-black/15"}`}
              >
                <p className="text-[10px] font-semibold uppercase tracking-wider text-slate-600">
                  {item.role === "user" ? "Developer" : "Agent"}
                </p>
                <p className="mt-1 whitespace-pre-wrap text-xs leading-5 text-slate-300">
                  {item.content}
                </p>
                <p className="mt-2 text-[10px] text-slate-700">
                  {new Date(item.created_at).toLocaleTimeString()}
                </p>
              </div>
            </div>
          ))
        ) : (
          <Empty text="Send guidance while the coding agent is active." />
        )}
      </div>
      <form
        onSubmit={submit}
        className="flex gap-2 border-t border-white/[.06] p-4"
      >
        <textarea
          disabled={!active}
          value={message}
          onChange={(e) => setMessage(e.target.value)}
          rows={2}
          placeholder={
            active
              ? "Steer the agent: preserve the API, run the focused test, stop and explain…"
              : "Start or retry the task to activate steering"
          }
          className="flex-1 resize-none rounded-lg border border-white/[.09] bg-black/20 px-3 py-2 text-sm outline-none placeholder:text-slate-700 focus:border-teal-300/50 disabled:opacity-50"
        />
        <button
          disabled={sending || !message.trim() || !active}
          className="self-end rounded-lg bg-teal-300 p-3 text-slate-950 disabled:opacity-40"
        >
          <Send className="size-4" />
        </button>
      </form>
    </Panel>
  );
}
function ModelLog({ detail }: { detail: TaskDetail }) {
  const traces = detail.events.filter((event) =>
    [
      "model.prompt",
      "model.response",
      "model.error",
      "model.fallback",
      "model.protocol_warning",
    ].includes(event.type),
  );
  return (
    <Panel>
      <PanelTitle
        icon={Activity}
        title="Model provider log"
        subtitle="Provider transitions are always recorded; exact prompts and responses require verbose logging"
      />
      {!detail.task.verbose_logging ? (
        <div className="border-b border-amber-300/10 bg-amber-300/[.03] px-5 py-3 text-xs text-amber-200">
          Verbose prompt and response logging was disabled. Provider errors,
          protocol recovery, and fallback attempts are still recorded without
          repository content.
        </div>
      ) : (
        <div className="border-b border-red-300/10 bg-red-300/[.03] px-5 py-3 text-xs text-red-200">
          These logs can contain source code, task instructions, tool results,
          provider errors, and model output. Treat them as sensitive evidence.
        </div>
      )}
      <div className="space-y-4 p-5">
        {traces.length ? (
          traces.map((event) => (
            <article
              key={event.id}
              className="overflow-hidden rounded-lg border border-white/[.07] bg-black/20"
            >
              <header className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[.06] px-4 py-3">
                <span
                  className={
                    event.type === "model.prompt"
                      ? "text-blue-300"
                      : event.type === "model.response"
                        ? "text-emerald-300"
                        : event.type === "model.fallback" ||
                            event.type === "model.protocol_warning"
                          ? "text-amber-300"
                          : "text-red-300"
                  }
                >
                  {event.type === "model.prompt"
                    ? "PROMPT"
                    : event.type === "model.response"
                      ? "RESPONSE"
                      : event.type === "model.fallback"
                        ? "FALLBACK"
                        : event.type === "model.protocol_warning"
                          ? "PROTOCOL RECOVERY"
                          : "PROVIDER ERROR"}
                </span>
                <span className="font-mono text-[10px] text-slate-600">
                  {String(event.data.provider || "model")} ·{" "}
                  {String(event.data.model || "auto")} ·{" "}
                  {new Date(event.created_at).toLocaleTimeString()}
                </span>
              </header>
              <pre className="max-h-[560px] overflow-auto whitespace-pre-wrap break-words p-4 font-mono text-[11px] leading-5 text-slate-300">
                {event.detail}
              </pre>
            </article>
          ))
        ) : (
          <Empty
            text={
              detail.task.verbose_logging
                ? "Waiting for the next model invocation."
                : "No provider errors, protocol recoveries, or fallback attempts were recorded."
            }
          />
        )}
      </div>
    </Panel>
  );
}
function Plan({ detail }: { detail: TaskDetail }) {
  const plan = detail.artifacts.plan;
  if (!plan)
    return (
      <Panel>
        <Empty text="The plan will appear after repository inspection." />
      </Panel>
    );
  return (
    <div className="grid gap-5 md:grid-cols-3">
      <ListPanel title="Requirements" items={plan.requirements} />
      <ListPanel title="Implementation steps" items={plan.steps} numbered />
      <ListPanel title="Acceptance criteria" items={plan.acceptance} />
    </div>
  );
}
function ListPanel({
  title,
  items,
  numbered,
}: {
  title: string;
  items: string[];
  numbered?: boolean;
}) {
  return (
    <Panel>
      <PanelTitle icon={ListChecks} title={title} />
      <ol className="space-y-3 p-5">
        {items.map((item, index) => (
          <li
            key={item}
            className="flex gap-3 text-xs leading-5 text-slate-400"
          >
            <span className="grid size-5 shrink-0 place-items-center rounded-full bg-teal-300/10 font-mono text-[10px] text-teal-300">
              {numbered ? index + 1 : <Check className="size-3" />}
            </span>
            {item}
          </li>
        ))}
      </ol>
    </Panel>
  );
}
function Changes({ detail }: { detail: TaskDetail }) {
  const changes = detail.artifacts.changes;
  const taskId = detail.task.id;
  const revision = changes?.revision;
  const [selectedPath, setSelectedPath] = useState("");
  const [result, setResult] = useState<{
    path: string;
    revision: string;
    diff: string;
    error: string;
  } | null>(null);

  useEffect(() => {
    if (!selectedPath || !revision) return;
    let active = true;
    void api.taskChangeDiff(taskId, selectedPath).then(
      (value) => {
        if (!active) return;
        const current = value.revision === revision;
        setResult({
          path: selectedPath,
          revision,
          diff: current ? value.diff : "",
          error: current ? "" : "File changes have changed. Refresh the task before reviewing this diff.",
        });
      },
      (cause: unknown) => {
        if (!active) return;
        setResult({
          path: selectedPath,
          revision,
          diff: "",
          error: describeApiError(cause),
        });
      },
    );
    return () => { active = false; };
  }, [taskId, selectedPath, revision]);

  if (!changes)
    return (
      <Panel>
        <Empty text="File changes will appear during implementation." />
      </Panel>
    );
  const loaded = result?.path === selectedPath && result.revision === revision;
  const selectedPatch = loaded ? result.diff : "";
  const error = loaded ? result.error : "";
  return (
    <div className="grid gap-5 xl:grid-cols-[280px_1fr]">
      <Panel>
        <PanelTitle icon={FileCode2} title="Changed files" />
        <ChangedFilesExplorer
          taskId={taskId}
          revision={changes.revision}
          fileCount={changes.file_count}
          selectedPath={selectedPath}
          onSelect={setSelectedPath}
        />
      </Panel>
      <Panel className="overflow-hidden">
        <div className="flex items-center justify-between gap-3 border-b border-white/[.06] px-4 py-3">
          <span className="truncate font-mono text-xs">
            {selectedPath || "Select a changed file"}
          </span>
          <span className="shrink-0 text-[10px] text-slate-600">File diff</span>
        </div>
        {error ? (
          <p role="alert" className="p-5 text-xs text-red-400">{error}</p>
        ) : selectedPatch ? (
          <DiffEditor
            height="520px"
            language="diff"
            theme="vs-dark"
            original=""
            modified={selectedPatch}
            options={{
              readOnly: true,
              minimap: { enabled: false },
              renderSideBySide: false,
              fontSize: 12,
              padding: { top: 16 },
            }}
          />
        ) : (
          <Empty
            text={
              selectedPath
                ? loaded
                  ? "No patch is available for this file."
                  : "Loading file diff..."
                : "Select a changed file to review its diff."
            }
          />
        )}
      </Panel>
    </div>
  );
}

function TerminalPanel({ detail }: { detail: TaskDetail }) {
  if (!detail.sandbox)
    return (
      <Panel>
        <Empty text="An isolated sandbox and persistent worktree are created when the task starts." />
      </Panel>
    );
  return (
    <Panel className="overflow-hidden">
      <div className="border-b border-white/[.06] px-5 py-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2 text-xs">
            <span className="size-2 rounded-full bg-emerald-400" />
            Connected to {detail.sandbox.provider} sandbox{" "}
            <span className="text-slate-700">·</span>
            <span className="font-mono text-slate-500">
              {detail.sandbox.container_id?.slice(0, 12) || detail.sandbox.id}
            </span>
          </div>
          <span className="flex items-center gap-1 text-[10px] font-semibold text-amber-300">
            <LockKeyhole className="size-3" /> ISOLATED SESSION
          </span>
        </div>
        <p className="mt-2 break-all font-mono text-[10px] text-slate-600">
          Worktree: {detail.sandbox.host_workspace || "preparing"} →{" "}
          {detail.sandbox.workspace}
        </p>
      </div>
      <SandboxTerminal sandboxId={detail.sandbox.id} />
    </Panel>
  );
}
function Tests({ detail }: { detail: TaskDetail }) {
  const tests = detail.artifacts.tests;
  if (!tests)
    return (
      <Panel>
        <Empty text="Test results will appear during the testing phase." />
      </Panel>
    );
  const commands =
    tests.commands
      ?.flat()
      .map((command) => `$ ${command}`)
      .join("\n") || "$ no governed test command";
  return (
    <div className="grid gap-5 md:grid-cols-4">
      <Stat label="Passed" value={tests.passed} color="text-emerald-300" />
      <Stat label="Failed" value={tests.failed} color="text-red-300" />
      <Stat label="Skipped" value={tests.skipped} color="text-amber-300" />
      <Stat
        label="Duration"
        value={`${tests.duration}s`}
        color="text-blue-300"
      />
      <Panel className="md:col-span-4">
        <PanelTitle icon={TerminalSquare} title="Test output" />
        <pre className="overflow-x-auto p-5 font-mono text-xs text-emerald-300">
          {commands}
          {"\n"}
          {tests.output}
        </pre>
      </Panel>
    </div>
  );
}
function Stat({
  label,
  value,
  color,
}: {
  label: string;
  value: string | number;
  color: string;
}) {
  return (
    <Panel className="p-5">
      <p className="text-xs text-slate-600">{label}</p>
      <p className={`mt-2 font-mono text-3xl ${color}`}>{value}</p>
    </Panel>
  );
}
function Security({ detail }: { detail: TaskDetail }) {
  const security = detail.artifacts.security;
  if (!security)
    return (
      <Panel>
        <Empty text="Deterministic scanner results will appear after tests." />
      </Panel>
    );
  return (
    <div className="grid gap-5 lg:grid-cols-[1fr_320px]">
      <Panel>
        <PanelTitle
          icon={ShieldCheck}
          title="Security toolchain"
          subtitle="Deterministic evidence, not model opinion"
        />
        <div className="divide-y divide-white/[.05]">
          {Object.entries(security.scanners).map(([name, status]) => (
            <div
              key={name}
              className="flex items-center justify-between px-5 py-4"
            >
              <div className="flex items-center gap-3">
                <CheckCircle2 className="size-4 text-emerald-400" />
                <span className="text-sm">{name}</span>
              </div>
              <span className="text-xs capitalize text-emerald-300">
                {status}
              </span>
            </div>
          ))}
        </div>
      </Panel>
      <div className="grid grid-cols-3 gap-3 lg:grid-cols-1">
        <Stat label="High" value={security.high} color="text-red-300" />
        <Stat label="Medium" value={security.medium} color="text-amber-300" />
        <Stat label="Low" value={security.low} color="text-blue-300" />
      </div>
    </div>
  );
}
function Governance({ events }: { events: TimelineEvent[] }) {
  const capabilities = [
    ["repository.read", "allow"],
    ["repository.write", "allow"],
    ["test.run", "allow"],
    ["build.run", "allow"],
    ["git.commit", "approval"],
    ["git.push", "approval"],
    ["production.deploy", "deny"],
    ["host.credentials.read", "deny"],
  ];
  const governed = events.filter(
    (e) =>
      e.type.startsWith("tool") ||
      e.type.startsWith("approval") ||
      e.type.startsWith("git") ||
      e.type.startsWith("runtime_supervision"),
  );
  return (
    <div className="grid gap-5 lg:grid-cols-[360px_1fr]">
      <Panel>
        <PanelTitle
          icon={Fingerprint}
          title="Developer Agent"
          subtitle="did:local:developer"
        />
        <div className="p-5">
          <p className="mb-3 text-[10px] font-semibold uppercase tracking-wider text-slate-600">
            development-v1 capabilities
          </p>
          <div className="space-y-2">
            {capabilities.map(([name, decision]) => (
              <div
                key={name}
                className="flex items-center justify-between rounded-lg bg-black/15 px-3 py-2 font-mono text-xs"
              >
                <span>{name}</span>
                <span
                  className={
                    decision === "allow"
                      ? "text-emerald-300"
                      : decision === "approval"
                        ? "text-amber-300"
                        : "text-red-300"
                  }
                >
                  {decision === "allow"
                    ? "ALLOW"
                    : decision === "approval"
                      ? "APPROVAL"
                      : "DENY"}
                </span>
              </div>
            ))}
          </div>
        </div>
      </Panel>
      <Panel>
        <PanelTitle
          icon={Activity}
          title="Governance events"
          subtitle="Newest decisions first"
        />
        <div className="p-5">
          <PaginatedEventList events={governed} />
        </div>
      </Panel>
    </div>
  );
}
function TimelinePanel({ events }: { events: TimelineEvent[] }) {
  return (
    <Panel className="mx-auto max-w-4xl">
      <PanelTitle
        icon={Activity}
        title="Task timeline"
        subtitle="Newest durable evidence first"
      />
      <div className="p-6">
        <PaginatedEventList events={events} />
      </div>
    </Panel>
  );
}
function PaginatedEventList({
  events,
  pageSize = 10,
}: {
  events: TimelineEvent[];
  pageSize?: number;
}) {
  const [page, setPage] = useState(1);
  const ordered = enrichDeniedToolEvents(events).sort(
    (left, right) => right.id - left.id,
  );
  const pages = Math.max(1, Math.ceil(ordered.length / pageSize));
  const currentPage = Math.min(page, pages);
  const visible = ordered.slice(
    (currentPage - 1) * pageSize,
    currentPage * pageSize,
  );
  return (
    <>
      <EventList events={visible} />
      {ordered.length > pageSize && (
        <div className="mt-5 flex items-center justify-between border-t border-white/[.06] pt-4">
          <button
            disabled={currentPage === 1}
            onClick={() => setPage((value) => Math.max(1, value - 1))}
            className="inline-flex items-center gap-1 rounded-lg border border-white/[.08] px-3 py-2 text-xs text-slate-400 disabled:opacity-30"
          >
            <ChevronLeft className="size-3.5" />
            Newer
          </button>
          <span className="text-[10px] text-slate-600">
            Page {currentPage} of {pages} · {ordered.length} records
          </span>
          <button
            disabled={currentPage === pages}
            onClick={() => setPage((value) => Math.min(pages, value + 1))}
            className="inline-flex items-center gap-1 rounded-lg border border-white/[.08] px-3 py-2 text-xs text-slate-400 disabled:opacity-30"
          >
            Older
            <ChevronRight className="size-3.5" />
          </button>
        </div>
      )}
    </>
  );
}
function EventList({
  events,
  compact,
}: {
  events: TimelineEvent[];
  compact?: boolean;
}) {
  if (!events.length) return <Empty text="No events recorded yet." />;
  const enriched = enrichDeniedToolEvents(events);
  return (
    <div className="space-y-0">
      {enriched.map((event, index) => (
        <div key={event.id} className="relative flex gap-3 pb-5 last:pb-0">
          {index < enriched.length - 1 && (
            <span className="absolute left-[7px] top-4 h-full w-px bg-white/[.07]" />
          )}
          <span
            className={`relative mt-1.5 size-3.5 shrink-0 rounded-full border-2 border-[#0d121b] ${event.severity === "warning" ? "bg-amber-400" : event.severity === "error" ? "bg-red-400" : "bg-teal-300"}`}
          />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <p className="text-xs font-medium">{event.title}</p>
              <span className="font-mono text-[9px] text-slate-700">
                {event.type}
              </span>
            </div>
            {!compact && (
              <p className="mt-1 text-xs leading-5 text-slate-500">
                {event.detail}
              </p>
            )}
            {!compact && <ToolDecisionDetails event={event} />}
            <p className="mt-1 text-[10px] text-slate-700">
              {new Date(event.created_at).toLocaleTimeString()}
            </p>
          </div>
        </div>
      ))}
    </div>
  );
}
function Evidence({ taskId }: { taskId: string }) {
  const [bundle, setBundle] = useState<Record<string, unknown> | null>(null);
  useEffect(() => {
    fetch(`${API_URL}/api/tasks/${taskId}/evidence`)
      .then((r) => r.json())
      .then(setBundle);
  }, [taskId]);
  const names = bundle ? Object.keys(bundle) : [];
  return (
    <Panel>
      <PanelTitle
        icon={FileText}
        title="Evidence bundle"
        subtitle="Exportable task, plan, tests, security, governance, and result records"
      />
      <div className="grid gap-3 p-5 sm:grid-cols-2 lg:grid-cols-4">
        {names.map((name) => (
          <div
            key={name}
            className="rounded-lg border border-white/[.06] bg-black/15 p-4"
          >
            <FileText className="size-4 text-teal-300" />
            <p className="mt-3 font-mono text-xs">{name}.json</p>
            <p className="mt-1 text-[10px] text-slate-600">
              Preserved evidence
            </p>
          </div>
        ))}
        {!names.length && (
          <Empty text="Evidence is generated as the workflow progresses." />
        )}
      </div>
    </Panel>
  );
}
function Empty({ text }: { text: string }) {
  return (
    <div className="p-10 text-center">
      <Clock3 className="mx-auto size-5 text-slate-700" />
      <p className="mt-3 text-sm text-slate-600">{text}</p>
    </div>
  );
}

function ApprovalDialog({
  detail,
  busy,
  approve,
  deny,
}: {
  detail: TaskDetail;
  busy: boolean;
  approve: () => void;
  deny: () => void;
}) {
  const { approval, task, artifacts, project } = detail;
  if (!approval) return null;
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-black/75 p-4 backdrop-blur-sm">
      <div className="w-full max-w-md overflow-hidden rounded-2xl border border-amber-300/20 bg-[#111721] shadow-[0_30px_100px_rgba(0,0,0,.6)]">
        <div className="border-b border-white/[.07] bg-amber-300/[.04] p-5">
          <div className="flex items-center gap-3">
            <span className="grid size-10 place-items-center rounded-xl bg-amber-300/10">
              <LockKeyhole className="size-5 text-amber-300" />
            </span>
            <div>
              <p className="text-[10px] font-semibold uppercase tracking-[.18em] text-amber-300">
                Approval required
              </p>
              <h2 className="mt-1 text-lg font-semibold">
                Authorize scoped action
              </h2>
            </div>
          </div>
        </div>
        <div className="space-y-4 p-5">
          <ApprovalRow label="Action" value={approval.action} mono />
          <ApprovalRow label="Repository" value={project.name} />
          <ApprovalRow label="Branch" value={task.branch} mono />
          <div className="grid grid-cols-2 gap-3">
            <div className="rounded-lg bg-emerald-400/[.06] p-3">
              <CheckCircle2 className="size-4 text-emerald-400" />
              <p className="mt-2 text-xs">
                {artifacts.tests?.passed ?? 0} tests passed
              </p>
            </div>
            <div className="rounded-lg bg-emerald-400/[.06] p-3">
              <ShieldCheck className="size-4 text-emerald-400" />
              <p className="mt-2 text-xs">No high findings</p>
            </div>
          </div>
          <p className="text-[11px] leading-5 text-slate-500">
            This approval applies only to this commit, repository, branch, and
            reviewed diff. It does not authorize future actions.
          </p>
        </div>
        <div className="flex gap-3 border-t border-white/[.07] p-5">
          <button
            disabled={busy}
            onClick={deny}
            className="flex flex-1 items-center justify-center gap-2 rounded-lg border border-red-400/20 py-2.5 text-sm text-red-300 hover:bg-red-400/10"
          >
            <XCircle className="size-4" /> Deny
          </button>
          <button
            disabled={busy}
            onClick={approve}
            className="flex flex-1 items-center justify-center gap-2 rounded-lg bg-teal-300 py-2.5 text-sm font-semibold text-slate-950 hover:bg-teal-200"
          >
            <CheckCircle2 className="size-4" /> Approve
          </button>
        </div>
      </div>
    </div>
  );
}
function ModelRecoveryDialog({
  recovery,
  runtime,
  busy,
  resolve,
}: {
  recovery: NonNullable<TaskDetail["model_recovery"]>;
  runtime: RuntimeStatus | null;
  busy: boolean;
  resolve: (
    decision: "retry" | "change_model" | "fallback" | "cancel",
    model?: string,
  ) => void;
}) {
  const [model, setModel] = useState(recovery.model);
  const models =
    runtime?.models.filter(
      (item) => item.provider === recovery.provider && !item.fallback,
    ) ?? [];
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-black/80 p-4 backdrop-blur-sm">
      <div className="w-full max-w-lg overflow-hidden rounded-2xl border border-amber-300/20 bg-[#111721] shadow-[0_30px_100px_rgba(0,0,0,.6)]">
        <div className="border-b border-white/[.07] bg-amber-300/[.04] p-5">
          <div className="flex items-center gap-3">
            <span className="grid size-10 place-items-center rounded-xl bg-amber-300/10">
              <Clock3 className="size-5 text-amber-300" />
            </span>
            <div>
              <p className="text-[10px] font-semibold uppercase tracking-[.18em] text-amber-300">
                Agent paused
              </p>
              <h2 className="mt-1 text-lg font-semibold">
                Model turn needs a decision
              </h2>
            </div>
          </div>
        </div>
        <div className="space-y-4 p-5">
          <p className="text-xs leading-5 text-slate-400">
            {recovery.provider} model{" "}
            <span className="font-mono text-slate-200">{recovery.model}</span>{" "}
            failed after attempt {recovery.attempts}. The current agent context
            is retained while this dialog is open.
          </p>
          <div className="max-h-28 overflow-auto rounded-lg border border-red-300/10 bg-red-300/[.03] p-3 font-mono text-[10px] leading-4 text-red-200/80">
            {recovery.error}
          </div>
          <label className="block text-xs text-slate-400">
            Copilot model
            <select
              value={model}
              onChange={(event) => setModel(event.target.value)}
              className="mt-2 w-full rounded-lg border border-white/[.09] bg-black/20 px-3 py-2.5 text-sm text-slate-200"
            >
              <option value={recovery.model}>{recovery.model}</option>
              {models
                .filter((item) => item.name !== recovery.model)
                .map((item) => (
                  <option key={item.name} value={item.name}>
                    {item.name}
                  </option>
                ))}
            </select>
          </label>
          <div className="grid gap-2 sm:grid-cols-2">
            <button
              disabled={busy}
              onClick={() => resolve("retry")}
              className="rounded-lg bg-teal-300 px-3 py-2.5 text-sm font-semibold text-slate-950"
            >
              Retry same model
            </button>
            <button
              disabled={busy || model === recovery.model}
              onClick={() => resolve("change_model", model)}
              className="rounded-lg border border-blue-300/20 bg-blue-300/[.05] px-3 py-2.5 text-sm text-blue-200 disabled:opacity-40"
            >
              Use selected model
            </button>
            <button
              disabled={busy}
              onClick={() => resolve("fallback")}
              className="rounded-lg border border-amber-300/20 bg-amber-300/[.05] px-3 py-2.5 text-sm text-amber-200"
            >
              Use {recovery.fallback_model}
            </button>
            <button
              disabled={busy}
              onClick={() => resolve("cancel")}
              className="rounded-lg border border-red-300/20 bg-red-300/[.05] px-3 py-2.5 text-sm text-red-200"
            >
              Cancel run
            </button>
          </div>
          <p className="text-[10px] leading-4 text-slate-600">
            If no decision is made, the configured fallback is selected
            automatically when the recovery window expires.
          </p>
        </div>
      </div>
    </div>
  );
}
function ApprovalRow({
  label,
  value,
  mono,
}: {
  label: string;
  value: string;
  mono?: boolean;
}) {
  return (
    <div className="flex items-center justify-between text-xs">
      <span className="text-slate-600">{label}</span>
      <span className={mono ? "font-mono text-slate-300" : "text-slate-300"}>
        {value}
      </span>
    </div>
  );
}
