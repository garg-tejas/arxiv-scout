import React from "react";
import ReactDOM from "react-dom/client";

import { App } from "./App";
import { ExampleApp } from "./ExampleApp";
import "./styles.css";

// /examples[/slug] shows a saved session instead, without starting one on the server.
const route = window.location.pathname.match(/^\/examples(?:\/([^/]*))?\/?$/);
const example = route ? route[1] ?? "" : null;

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>{example === null ? <App /> : <ExampleApp slug={example} />}</React.StrictMode>,
);
