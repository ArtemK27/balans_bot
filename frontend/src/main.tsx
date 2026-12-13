import { render } from "preact";

import { App } from "./App";
import { initTelegramWebApp } from "./telegram";

import "./styles.css";

const root = document.getElementById("app");

if (!root) {
  throw new Error("Не найден корневой элемент #app.");
}

render(<App />, root);
initTelegramWebApp();
