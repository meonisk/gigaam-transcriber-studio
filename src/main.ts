import { createApp } from "vue";
import { createPinia } from "pinia";
import App from "./App.vue";
import "./styles/main.css";
import { getCurrentWindow } from "@tauri-apps/api/window";
import RecordingIndicator from "./RecordingIndicator.vue";

if (getCurrentWindow().label === "indicator") {
  document.documentElement.classList.add("indicator");
  createApp(RecordingIndicator).mount("#app");
} else {
  const app = createApp(App);
  app.use(createPinia());
  app.mount("#app");
}
