import { useEffect, useState } from "react";
import { api } from "../api";

// DEV-05: the options come from the server (/api/models) and the choice is sent with every question.
export default function ModelPicker({ value, onChange, online }) {
  const [models, setModels] = useState([]);

  useEffect(() => {
    if (!online) return;
    api
      .models()
      .then((list) => {
        setModels(list);
        if (!value) onChange(list.find((m) => m.default)?.id || list[0]?.id || "");
      })
      .catch(() => setModels([]));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [online]);

  const current = models.find((m) => m.id === value);
  return (
    <span className={`status ${online ? (current && !current.available ? "warn" : "ok") : "down"}`}>
      <span className="dot" />
      {online && models.length ? (
        <select
          className="model-select"
          aria-label="Model"
          value={value}
          onChange={(e) => onChange(e.target.value)}
          title={current?.detail}
        >
          {models.map((m) => (
            <option key={m.id} value={m.id} disabled={!m.available}>
              {m.provider} · {m.model}
              {m.available ? "" : " (unavailable)"}
            </option>
          ))}
        </select>
      ) : (
        <span>{online ? "loading models…" : "API offline"}</span>
      )}
    </span>
  );
}
