import { useState } from "react";
import { api } from "../api";
import AnswerCard from "./AnswerCard";
import ErrorNotice from "./ErrorNotice";

export default function CompareView({ repo, model, onCite }) {
  const [question, setQuestion] = useState("");
  const [loading, setLoading] = useState(false);
  const [results, setResults] = useState(null);
  const [error, setError] = useState(null);

  async function run(e) {
    e.preventDefault();
    if (question.trim().length < 3) return;
    setLoading(true);
    setError(null);
    try {
      setResults(await api.compare({ repo, question, model: model || undefined }));
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="stack">
      <form className="card compare-form" onSubmit={run}>
        <p className="muted">
          Runs the same question through all three experimental conditions with the same LLM, so you can
          see what repository history adds.
        </p>
        <div className="form-row">
          <input
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="Question to compare across conditions…"
          />
          <button className="primary" disabled={loading || question.trim().length < 3}>
            {loading ? "Running 3 conditions…" : "Compare"}
          </button>
        </div>
      </form>
      <ErrorNotice error={error} />
      {loading && (
        <div className="compare-grid">
          {[0, 1, 2].map((i) => <div key={i} className="card skeleton" />)}
        </div>
      )}
      {results && !loading && (
        <div className="compare-grid">
          {results.map((r) => (
            <AnswerCard key={r.condition} result={r} onCite={onCite} compact />
          ))}
        </div>
      )}
    </div>
  );
}
