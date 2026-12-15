import { getText } from "./api";

/** Exports are checked and logged on the server, so the text always comes from there. */
export async function copyReport(runId: string): Promise<void> {
  await navigator.clipboard.writeText(await getText(`/api/runs/${runId}/export`));
}

export async function downloadReport(runId: string): Promise<void> {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([await getText(`/api/runs/${runId}/export`)], { type: "text/markdown" }));
  a.download = `neocortex-report-${runId}.md`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}
