import "./fonts.css";
import "./styles.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";

// The shared script (common.js) owns sign-in, first-admin setup and password screens. It resolves to the
// signed-in user's config, or to null after drawing one of those screens, in which case the app stays out of the way.
async function start() {
  const cfg = await window.boot?.();
  if (!cfg) return;
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <App cfg={cfg} />
    </StrictMode>,
  );
}
void start();
