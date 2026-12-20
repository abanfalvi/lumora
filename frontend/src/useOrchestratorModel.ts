import { useEffect, useState } from "react";
import { api } from "./api";

/** The name of the model the orchestrator currently runs on; null until loaded. */
export function useOrchestratorModel(): string | null {
  const [name, setName] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    api
      .getOrchestratorModel()
      .then((model) => !cancelled && setName(model.name))
      .catch(() => !cancelled && setName(null));
    return () => {
      cancelled = true;
    };
  }, []);
  return name;
}
