import { createContext, useContext } from "react";
import type { Config, Me } from "./api";

export type AppCtxValue = { cfg: Config; me: Me | null; canRun: boolean; canExport: boolean };
export const AppCtx = createContext<AppCtxValue | null>(null);
export const useApp = (): AppCtxValue => {
  const v = useContext(AppCtx);
  if (!v) throw new Error("AppCtx missing");
  return v;
};
