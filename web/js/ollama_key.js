import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

async function post(path, data) {
  const response = await api.fetchApi("/modeljutsu/ollama/" + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  if (!response.ok) throw new Error("Ollama key request failed (" + response.status + ").");
  return response.json();
}

app.registerExtension({
  name: "ModelJutsu.OllamaKey",
  getCustomWidgets() {
    return {
      MODELJUTSU_OLLAMA_KEY(node, name) {
        const box = document.createElement("div");
        box.style.cssText = "display:flex;flex-direction:column;gap:4px;font:12px sans-serif;color:var(--input-text,#ddd)";
        const field = document.createElement("input");
        field.type = "password";
        field.placeholder = "Ollama API key";
        field.setAttribute("aria-label", "Ollama API key");
        field.autocomplete = "off";
        field.className = "comfy-multiline-input";
        field.style.cssText = "box-sizing:border-box;width:100%;height:30px";
        const row = document.createElement("div");
        row.style.cssText = "display:flex;align-items:center;gap:6px;min-height:23px";
        const remember = document.createElement("input");
        remember.type = "checkbox";
        const label = document.createElement("label");
        label.append(remember, " Remember API key");
        label.title = "Save for this Windows account in Credential Manager";
        const update = document.createElement("button");
        const clear = document.createElement("button");
        update.type = clear.type = "button";
        update.textContent = "Update key";
        clear.textContent = "Clear saved key";
        const status = document.createElement("span");
        status.setAttribute("role", "status");
        row.append(label, update, clear);
        box.append(field, row, status);
        label.hidden = update.hidden = clear.hidden = true;

        let saved = false;
        let environment = false;
        let busy = false;
        function refresh(info) {
          saved = info.saved;
          environment = info.environment;
          label.hidden = !info.available || saved;
          update.hidden = clear.hidden = !saved;
          remember.checked = false;
          field.placeholder = saved ? "Saved key in use · enter a replacement" : "Ollama API key";
          status.textContent = saved ? "Saved in Windows Credential Manager" :
            environment ? "Using OLLAMA_API_KEY when blank" : "Session only";
        }
        async function manage(action, key) {
          if (busy) return;
          busy = field.disabled = remember.disabled = update.disabled = clear.disabled = true;
          try {
            const info = await post("credential", { action, key });
            if (action !== "status") field.value = "";
            refresh(info);
          } catch {
            remember.checked = false;
            status.textContent = action === "status" ? "Session only" : "Key change failed. Please retry.";
          } finally {
            busy = field.disabled = remember.disabled = update.disabled = clear.disabled = false;
          }
        }
        let pending = manage("status");
        function save() {
          const key = field.value.trim();
          if (key) pending = manage("save", key);
          else {
            status.textContent = "Enter an API key first";
            field.focus();
          }
        }
        remember.onchange = () => {
          if (remember.checked) save();
          else status.textContent = environment ? "Using OLLAMA_API_KEY when blank" : "Session only";
        };
        field.onchange = () => {
          if (remember.checked && !saved && field.value.trim()) save();
        };
        field.onkeydown = (event) => {
          event.stopPropagation();
          if (event.key === "Enter" && remember.checked && !saved) save();
        };
        update.onclick = save;
        clear.onclick = () => {
          if (window.confirm("Remove the saved Ollama key for this Windows account across all Model Jutsu workflows?"))
            pending = manage("clear");
        };

        const widget = node.addDOMWidget(name, "MODELJUTSU_OLLAMA_KEY", box, {
          socketless: true,
          getValue: () => "",
          setValue: () => {},
          getMinHeight: () => 84,
          getMaxHeight: () => 84,
        });
        widget.serialize = false;
        widget.serializeValue = async () => {
          if (!node.widgets.find(w => w.name === "prompt_maker")?.value) return "";
          await pending;
          const key = field.value.trim();
          if (!key && !saved && !environment) return "";
          const result = await post("key", key ? { key } : { use_saved: true });
          return result.ticket;
        };
        return { widget };
      },
    };
  },
});
