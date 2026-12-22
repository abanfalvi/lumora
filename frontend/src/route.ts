import { useEffect, useState } from "react";

/** Hash routes, so a reload keeps the view and the backend can serve the build as static files. */
export type Route =
  | { view: "home" }
  | { view: "chat"; id: number }
  | { view: "skills" }
  | { view: "models" }
  | { view: "calendar" }
  | { view: "scheduled" }
  | { view: "connectors" }
  | { view: "connector"; name: string };

export function parseRoute(hash: string): Route {
  const [, view, id] = hash.replace(/^#/, "").split("/");
  const numericId = Number(id);
  if (view === "chat" && Number.isInteger(numericId)) return { view, id: numericId };
  if (view === "connectors") return id ? { view: "connector", name: id } : { view: "connectors" };
  if (view === "skills" || view === "models" || view === "calendar" || view === "scheduled") return { view };
  return { view: "home" };
}

export function href(route: Route): string {
  switch (route.view) {
    case "home":
      return "#/";
    case "skills":
      return "#/skills";
    case "models":
      return "#/models";
    case "calendar":
      return "#/calendar";
    case "scheduled":
      return "#/scheduled";
    case "connectors":
      return "#/connectors";
    case "connector":
      return `#/connectors/${route.name}`;
    default:
      return `#/${route.view}/${route.id}`;
  }
}

export function navigate(route: Route): void {
  window.location.hash = href(route);
}

export function useRoute(): Route {
  const [route, setRoute] = useState(() => parseRoute(window.location.hash));
  useEffect(() => {
    const onChange = () => setRoute(parseRoute(window.location.hash));
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}
