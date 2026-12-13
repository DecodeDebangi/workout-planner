// Minimal MCP Apps bridge: JSON-RPC over postMessage with the host, no libraries.
const bridge = (() => {
  let nextId = 1;
  const pending = new Map();
  let onResult = () => {};

  function send(message) {
    window.parent.postMessage({ jsonrpc: "2.0", ...message }, "*");
  }
  function request(method, params) {
    const id = nextId++;
    send({ id, method, params });
    return new Promise((resolve, reject) => pending.set(id, { resolve, reject }));
  }
  function notify(method, params) {
    send({ method, params });
  }
  function applyTheme(context) {
    const theme = context && context.theme;
    if (theme === "dark" || theme === "light") document.documentElement.dataset.theme = theme;
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window.parent) return;
    const message = event.data;
    if (!message || message.jsonrpc !== "2.0") return;
    if (message.id !== undefined && pending.has(message.id)) {
      const { resolve, reject } = pending.get(message.id);
      pending.delete(message.id);
      message.error ? reject(message.error) : resolve(message.result);
      return;
    }
    if (message.method === "ui/notifications/tool-result") {
      const result = message.params || {};
      if (result.isError) {
        const text = (result.content || []).map((c) => c.text).join("\n");
        onResult(null, text || "Something went wrong.");
      } else {
        let data = result.structuredContent;
        if (data && data.result && Object.keys(data).length === 1) data = data.result;
        if (!data) {
          try { data = JSON.parse(result.content[0].text); } catch { data = null; }
        }
        onResult(data, data ? null : "No data came back.");
      }
      reportSize();
    } else if (message.method === "ui/notifications/host-context-changed") {
      applyTheme(message.params);
    }
  });

  function reportSize() {
    requestAnimationFrame(() => {
      const height = Math.ceil(document.documentElement.getBoundingClientRect().height);
      notify("ui/notifications/size-changed", { height });
    });
  }
  new ResizeObserver(reportSize).observe(document.body);

  return {
    start(handler) {
      onResult = handler;
      request("ui/initialize", {
        protocolVersion: "2026-01-26",
        appInfo: { name: "workout-planner", version: "0.1.0" },
        appCapabilities: {},
      })
        .then((result) => {
          applyTheme(result && result.hostContext);
          notify("ui/notifications/initialized", {});
        })
        .catch(() => notify("ui/notifications/initialized", {}));
    },
    openLink(url) {
      request("ui/open-link", { url }).catch(() => window.open(url, "_blank", "noopener"));
    },
  };
})();

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined && child !== false) {
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
  }
  return node;
}
