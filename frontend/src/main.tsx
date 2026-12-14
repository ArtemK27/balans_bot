/// <reference types="vite/client" />

import { render } from "preact";

import { App } from "./App";
import { initTelegramWebApp } from "./telegram";

import "./styles.css";

const root = document.getElementById("app");

if (!root) {
  throw new Error("Не найден корневой элемент #app.");
}

async function mount(container: HTMLElement): Promise<void> {
  if (import.meta.env.DEV) {
    const { maybeEnableDevPreview } = await import("./devPreview");
    maybeEnableDevPreview();
  }

  render(<App />, container);
  initTelegramWebApp();
}

void mount(root);
