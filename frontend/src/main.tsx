import React from "react";
import ReactDOM from "react-dom/client";

import { App } from "./App";
import "./styles.css";

async function renderApplication() {
  // The fixture entry is eliminated from production builds by Vite's DEV constant.
  const Root = import.meta.env.DEV && window.location.pathname === "/design-preview"
    ? (await import("./dev/DesignPreview")).DesignPreview
    : App;
  ReactDOM.createRoot(document.getElementById("root")!).render(
    <React.StrictMode><Root /></React.StrictMode>,
  );
}
void renderApplication();
