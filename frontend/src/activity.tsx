import {
  Button, Card, confirmDialog, describeError, EmptyState, getLocale, IconButton, JobBadge, JobCard, List, ListItem, Notice, Row, Section,
  Stack, t, toast, useExpert, useLocale,
  type JobState, type JobView,
} from "@forge/kit";
import * as legacy from "./legacy/workspace.js";
import { L, ui } from "./platform";

/* 状況。実行中のものは JobCard（進捗・中止・待ちの理由・順番・見込み）、終わったものは 1 行ずつ。
   以前は待ちの理由を受け取っても画面が一度も読まず、「GPU の空きを待っています」としか出なかった。 */

const BATCH_DONE = new Set(["succeeded", "partial", "failed", "canceled"]);
const isRunningJob = (job: any): boolean => !legacy.TERMINAL.has(job.status);
const isRunningBatch = (batch: any): boolean => !BATCH_DONE.has(batch.state);

/** 実行中の件数（ナビの印）。画像の差分セットは 1 件と数える。 */
export function activeCount(): number {
  const jobs = (legacy.state.jobs || []).filter(isRunningJob).length;
  const batches = (legacy.state.batches || []).filter(isRunningBatch).length;
  return Math.max(jobs + batches, ui.get().stage ? 1 : 0);
}

function relativeTime(value: string): string {
  const seconds = Math.max(0, (Date.now() - Date.parse(value)) / 1000);
  if (!Number.isFinite(seconds)) return "";
  if (seconds < 60) return t("time.now");
  if (seconds < 3600) return t("time.minutes", { n: Math.floor(seconds / 60) });
  if (seconds < 86400) return t("time.hours", { n: Math.floor(seconds / 3600) });
  return t("time.days", { n: Math.floor(seconds / 86400) });
}

function batchTitle(batch: any): string {
  return batch.axis === "view" ? t("activity.batchView") : t("activity.batch", { axis: String(batch.axis || "") });
}
function batchView(batch: any): JobView {
  const state: JobState = batch.state === "running" || batch.state === "queued" ? "running"
    : batch.state === "succeeded" ? "succeeded" : batch.state === "canceled" ? "canceled" : batch.state === "partial" ? "succeeded" : "failed";
  return {
    id: batch.id, title: batchTitle(batch), state,
    progress: batch.progress > 0 ? batch.progress : null,
    message: t("activity.batchCount", { done: batch.succeeded_count ?? 0, total: batch.requested_count ?? 0 }),
  };
}

async function cancelJob(id: string): Promise<void> {
  try { await legacy.call("jobs.cancel", { job_id: id }); }
  catch (error) { toast(describeError(error), "danger"); }
  await legacy.loadActivity();
}
async function cancelBatch(id: string): Promise<void> {
  try { await legacy.call("creative.batches.cancel", { batch_id: id }); }
  catch (error) { toast(describeError(error), "danger"); }
  await legacy.loadActivity();
}
async function clearHistory(): Promise<void> {
  // 走っているものは消えない。消えるのは終わった記録だけで、作った素材とその来歴は残る。
  const ok = await confirmDialog({ title: t("activity.clearTitle"), body: t("activity.clearBody"), confirmLabel: t("activity.clearConfirm") });
  if (!ok) return;
  try { await legacy.call("jobs.clear", {}); }
  catch (error) { toast(describeError(error), "danger"); return; }
  await legacy.loadActivity();
}

function FinishedJob({ job, expert }: { job: any; expert: boolean }) {
  const view = legacy.jobView(job);
  const detail = job.status === "failed" ? legacy.failure(job.error?.code) : null;
  const batch = job.request?.constraints?.creative_plan?.batch;
  const exit = detail
    ? <Button size="sm" data-exit-action={detail.action} onClick={() => legacy.runExit(detail.action, job)}>{L(detail.exit)}</Button>
    : job.status === "succeeded"
      ? <Button size="sm" variant="ghost" data-exit-action="rerun" onClick={() => legacy.runExit("rerun", job)}>{t("activity.again")}</Button>
      : undefined;
  return (
    <ListItem
      title={<Row><span className="mf-clamp" style={{ flex: "1 1 0", minWidth: 0 }}>{view.title === "(記録に指示が残っていません)" ? t("activity.noIntent") : view.title}</span><JobBadge state={view.state} /></Row>}
      sub={<>{relativeTime(job.updated_at)}{expert ? <span className="fk-mono"> · {job.id} · {job.phase || "-"}{job.error ? ` · ${job.error.code}` : ""}{batch ? ` · ${batch.id} ${batch.index + 1}/${batch.total}` : ""}</span> : null}</>}
      side={exit}>
      <div data-job-id={job.id} data-status={job.status} hidden />
      {detail && <div className="fk-hint" style={{ color: "var(--fk-danger)" }}>{L(detail.text)}</div>}
      {job.record_state === "degraded" && <div className="fk-hint" data-record-state="degraded">{t("activity.degraded")}</div>}
    </ListItem>
  );
}

export function ActivityView() {
  useLocale();
  ui.use((state) => state.revision);
  const error = ui.use((state) => state.activityError);
  const expert = useExpert();
  void getLocale();
  const jobs: any[] = legacy.state.jobs || [];
  // 差分セットは、別方向の候補（3D 用）だけを普段出す。ほかの軸はエキスパートで見る。
  const batches: any[] = (legacy.state.batches || []).filter((batch: any) => expert || batch.axis === "view");
  const running = jobs.filter(isRunningJob);
  const finished = jobs.filter((job) => !isRunningJob(job));
  const runningBatches = batches.filter(isRunningBatch);
  const doneBatches = batches.filter((batch) => !isRunningBatch(batch));
  const reload = () => void legacy.loadActivity();
  return (
    <Stack gap={5} data-activity>
      <Section title={t("activity.running")} action={<IconButton label={t("fk.refresh")} icon="refresh" data-refresh="activity" onClick={reload} />}>
        {error && <Notice tone="danger" actions={<Button size="sm" data-retry-activity onClick={reload}>{t("fk.retry")}</Button>}>{t("activity.unavailable")}</Notice>}
        {running.length + runningBatches.length === 0 && !error && <EmptyState>{t("activity.noneRunning")}</EmptyState>}
        {runningBatches.map((batch) => (
          <Card key={batch.id}>
            <JobCard job={batchView(batch)} onCancel={(id) => void cancelBatch(id)}
              actions={batch.axis === "view" ? <Button size="sm" onClick={() => void legacy.openViewCandidateBatch(batch)}>{t("activity.compare")}</Button> : undefined} />
          </Card>
        ))}
        {running.map((job) => (
          <Card key={job.id}>
            <JobCard job={legacy.jobView(job)} onCancel={(id) => void cancelJob(id)}
              // 走っているものが複数あるとき、どれを作る画面で見るかは利用者が決める。
              actions={job.id !== legacy.state.activeJob ? <Button size="sm" variant="ghost" data-attach-job={job.id} onClick={() => legacy.attachToJob(job.id)}>{t("activity.watch")}</Button> : undefined} />
          </Card>
        ))}
      </Section>
      {finished.length + doneBatches.length > 0 && (
        <Section title={t("activity.history")} hint={t("activity.historyHint")}
          action={finished.length > 0 ? <Button size="sm" variant="ghost" data-activity-clear onClick={() => void clearHistory()}>{t("activity.clear")}</Button> : undefined}>
          <List>
            {doneBatches.map((batch) => (
              <ListItem key={batch.id}
                title={<Row><span className="mf-clamp" style={{ flex: "1 1 0", minWidth: 0 }}>{batchTitle(batch)}</span><JobBadge state={batchView(batch).state} /></Row>}
                sub={<>{t("activity.batchCount", { done: batch.succeeded_count ?? 0, total: batch.requested_count ?? 0 })}{batch.state === "partial" ? ` · ${t("activity.partial")}` : ""}{expert ? <span className="fk-mono"> · {batch.id}</span> : null}</>}
                side={batch.axis === "view" ? <Button size="sm" onClick={() => void legacy.openViewCandidateBatch(batch)}>{t("activity.compare")}</Button> : undefined}>
                {expert && batch.child_job_ids?.length > 0 && (
                  <details className="fk-hint"><summary>{t("activity.children", { n: batch.child_job_ids.length })}</summary><pre className="fk-pre">{batch.child_job_ids.join("\n")}</pre></details>
                )}
              </ListItem>
            ))}
            {finished.map((job) => <FinishedJob key={job.id} job={job} expert={expert} />)}
          </List>
        </Section>
      )}
      {jobs.length + batches.length === 0 && !error && <p className="fk-hint">{t("activity.empty")}</p>}
    </Stack>
  );
}
