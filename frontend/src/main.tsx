import React from "react";
import ReactDOM from "react-dom/client";

import { App } from "./App";
import { ExampleApp } from "./ExampleApp";
import "./styles.css";

// ?example[=slug] shows a saved session instead, without starting one on the server.
const example = new URLSearchParams(window.location.search).get("example");

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>{example === null ? <App /> : <ExampleApp slug={example} />}</React.StrictMode>,
);
