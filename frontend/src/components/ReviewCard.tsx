import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Check, X } from "lucide-react";
import type { PersonaReview, ProfileKey } from "../types";

const TITLES: Record<ProfileKey, string> = {
  CHARACTER: "Character",
  PERSONALITY: "Personality",
  BACKSTORY: "Backstory",
};

interface Verdict {
  choice: "approve" | "reject" | null;
  feedback: string;
  /** A rejection counts only once its feedback is saved. */
  saved: boolean;
}

const isReviewed = (verdict: Verdict) => verdict.choice === "approve" || (verdict.choice === "reject" && verdict.saved);

const fieldTitle = (key: string) => key.charAt(0).toUpperCase() + key.slice(1).replaceAll("_", " ");

/** Short phrases read best as chips, sentences as a list. */
function Field({ name, values }: { name: string; values: string[] }) {
  const chips = values.every((value) => value.length <= 48);
  return (
    <section className="review-field">
      <h4>{fieldTitle(name)}</h4>
      <ul className={chips ? "review-chips" : "review-bullets"}>
        {values.map((value, index) => (
          <li key={index}>{value}</li>
        ))}
      </ul>
    </section>
  );
}

interface Props {
  review: PersonaReview;
  /** Kept mounted while a turn runs, so the choices survive a send that fails. */
  hidden: boolean;
  onSubmit: (summary: string) => void;
}

export function ReviewCard({ review, hidden, onSubmit }: Props) {
  const [verdicts, setVerdicts] = useState(
    () =>
      Object.fromEntries(
        review.profiles.map((profile) => [
          profile.key,
          { choice: profile.approved ? "approve" : null, feedback: "", saved: false },
        ]),
      ) as Record<ProfileKey, Verdict>,
  );
  const [active, setActive] = useState<ProfileKey>(
    () => (review.profiles.find((profile) => !profile.approved) ?? review.profiles[0]).key,
  );

  const profile = review.profiles.find((candidate) => candidate.key === active)!;
  const verdict = verdicts[active];
  const reviewed = review.profiles.filter((candidate) => isReviewed(verdicts[candidate.key])).length;

  // The feedback box makes the card taller, which would push its buttons below the transcript's edge.
  const cardRef = useRef<HTMLDivElement>(null);
  const rejecting = verdict.choice === "reject";
  useEffect(() => {
    if (rejecting) cardRef.current?.scrollIntoView({ block: "end" });
  }, [rejecting, active]);

  const update = (change: Partial<Verdict>) =>
    setVerdicts((previous) => ({ ...previous, [active]: { ...previous[active], ...change } }));

  /** Record a finished verdict and move on to the next profile still waiting for one. */
  const decide = (change: Partial<Verdict>) => {
    update(change);
    const keys = review.profiles.map((candidate) => candidate.key);
    const start = keys.indexOf(active);
    const next = [...keys.slice(start + 1), ...keys.slice(0, start)].find((key) => !isReviewed(verdicts[key]));
    if (next) setActive(next);
  };

  const submit = () => {
    const lines = review.profiles.map(({ key }) =>
      verdicts[key].choice === "approve"
        ? `✅ ${TITLES[key]}: approved`
        : `❌ ${TITLES[key]}: changes requested\n${verdicts[key].feedback.trim()}`,
    );
    onSubmit(`Persona review\n\n${lines.join("\n\n")}`);
  };

  const switchTab = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    const keys = review.profiles.map((candidate) => candidate.key);
    const next = keys[(keys.indexOf(active) + step + keys.length) % keys.length];
    setActive(next);
    event.currentTarget.querySelector<HTMLButtonElement>(`#review-tab-${next}`)?.focus();
  };

  const fields = Object.entries(profile.fields).filter(([, values]) => values.length > 0);

  return (
    <div className="review" hidden={hidden} ref={cardRef}>
      <div className="review-label">
        <span className="review-dot" />
        Human review · waiting for your decision
      </div>
      <div className="review-box">
        <div className="review-tabs" role="tablist" aria-label="Profiles to review" onKeyDown={switchTab}>
          {review.profiles.map(({ key }) => (
            <button
              key={key}
              id={`review-tab-${key}`}
              role="tab"
              aria-selected={key === active}
              tabIndex={key === active ? 0 : -1}
              className="review-tab"
              onClick={() => setActive(key)}
            >
              {TITLES[key]}
              {!isReviewed(verdicts[key]) ? (
                <span className="review-mark pending" aria-label="not reviewed" />
              ) : verdicts[key].choice === "approve" ? (
                <Check className="review-mark approved" size={15} aria-label="approved" />
              ) : (
                <X className="review-mark rejected" size={15} aria-label="rejected" />
              )}
            </button>
          ))}
        </div>

        <div className="review-panel" role="tabpanel" key={active}>
          {profile.approved && <p className="hint">You approved this profile in the previous round.</p>}
          {active === "CHARACTER" && review.images.length > 0 && (
            <div className="review-images">
              {review.images.map((url, index) => (
                <a key={url} href={url} target="_blank" rel="noreferrer">
                  <img src={url} alt={`Sample ${index + 1}`} />
                </a>
              ))}
            </div>
          )}
          {fields.length === 0 && <p className="hint">This profile has no summary.</p>}
          {fields.map(([name, values]) => (
            <Field key={name} name={name} values={values} />
          ))}
        </div>

        <div className="review-actions">
          <div className="review-choices">
            <button
              className="button approve"
              aria-pressed={verdict.choice === "approve"}
              onClick={() => decide({ choice: "approve" })}
            >
              <Check size={16} /> Approve
            </button>
            <button
              className="button danger"
              aria-pressed={verdict.choice === "reject"}
              onClick={() => update({ choice: "reject" })}
            >
              <X size={16} /> Reject
            </button>
          </div>
          {verdict.choice === "reject" && (
            <div className="review-feedback">
              <textarea
                key={active}
                autoFocus
                rows={3}
                value={verdict.feedback}
                placeholder={`What should change in the ${TITLES[active].toLowerCase()}? (required)`}
                aria-label={`Feedback on the ${TITLES[active].toLowerCase()}`}
                onChange={(event) => update({ feedback: event.target.value, saved: false })}
              />
              <button
                className="button"
                disabled={!verdict.feedback.trim() || verdict.saved}
                onClick={() => decide({ saved: true })}
              >
                {verdict.saved ? "Saved" : "Save feedback"}
              </button>
            </div>
          )}
        </div>

        <div className="review-footer">
          <span className="muted small">
            {reviewed} of {review.profiles.length} reviewed
          </span>
          <button className="button primary" disabled={reviewed < review.profiles.length} onClick={submit}>
            Submit review
          </button>
        </div>
      </div>
    </div>
  );
}
