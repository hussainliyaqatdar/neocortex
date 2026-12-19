import { useEffect, useMemo, useState } from "react";
import { AssistantRuntimeProvider, useExternalStoreRuntime, type ThreadMessageLike } from "@assistant-ui/react";
import { api, type Config, type Me } from "./api";
import { messagesOf } from "./convert";
import { actions, useStore } from "./store";
import { Sidebar } from "./components/Sidebar";
import { Topbar } from "./components/Topbar";
import { ThreadView } from "./components/Thread";
import { ReportPanel } from "./components/ReportPanel";
import { AppCtx } from "./ctx";

const LIVE = new Set(["queued", "running", "loading"]);

export function App({ cfg }: { cfg: Config }) {
  const [me, setMe] = useState<Me | null>(null);
  const [sideOpen, setSideOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const runs = useStore((s) => s.runs);
  const thread = useStore((s) => s.thread);
  const panel = useStore((s) => s.panel);

  useEffect(() => {
    api<Me>("/api/me").then(setMe).catch(() => {});
    void actions.loadWarehouses();
    void actions.loadHistory().then(() => {
      if (location.hash.length > 1) actions.open(location.hash.slice(1));
    });
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && actions.closePanel();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  const list = useMemo(() => thread.map((id) => runs[id]).filter(Boolean), [thread, runs]);
  const messages = useMemo(() => messagesOf(list), [list]);
  const isRunning = list.some((r) => LIVE.has(r.status));
  // opening a report gives it the room: the sidebar steps aside on screens where all three would crowd the thread
  const hasPanel = !!panel;
  const [wasCollapsed, setWasCollapsed] = useState<boolean | null>(null);
  useEffect(() => {
    if (hasPanel && wasCollapsed === null && window.innerWidth < 1760 && window.innerWidth > 960) {
      setWasCollapsed(collapsed);
      setCollapsed(true);
    } else if (!hasPanel && wasCollapsed !== null) {
      setCollapsed(wasCollapsed);
      setWasCollapsed(null);
    }
  }, [hasPanel]); // eslint-disable-line react-hooks/exhaustive-deps
  const canRun = !!me && cfg.user.permissions.includes("run_analysis") && me.actions.run;

  const runtime = useExternalStoreRuntime<ThreadMessageLike>({
    isRunning,
    messages,
    convertMessage: (m) => m,
    onCancel: async () => {
      const live = list.find((r) => r.status === "queued" || r.status === "running");
      if (live) await actions.cancel(live.id);
    },
    onNew: async (m) => {
      const part = m.content.find((p) => p.type === "text");
      const text = (part && "text" in part ? part.text : "").trim();
      if (text.length < 10) return actions.setNotice("Write at least 10 characters so the analyst has something to work with.", text);
      await actions.start(text);
    },
  });

  const canExport = !!me?.actions.export && cfg.user.permissions.includes("export");
  return (
    <AppCtx.Provider value={{ cfg, me, canRun, canExport }}>
    <AssistantRuntimeProvider runtime={runtime}>
      <div className={`nc-app ${sideOpen ? "is-side-open" : ""} ${collapsed ? "is-side-collapsed" : ""} ${panel ? "has-panel" : ""}`}>
        <Sidebar cfg={cfg} onNavigate={() => setSideOpen(false)} />
        <div className="nc-scrim" onClick={() => setSideOpen(false)} />
        <main className="nc-main">
          <Topbar cfg={cfg} onMenu={() => (window.innerWidth <= 960 ? setSideOpen((v) => !v) : setCollapsed((v) => !v))} />
          <ThreadView cfg={cfg} me={me} canRun={canRun} />
        </main>
        <ReportPanel me={me} canExport={canExport} />
      </div>
    </AssistantRuntimeProvider>
    </AppCtx.Provider>
  );
}
