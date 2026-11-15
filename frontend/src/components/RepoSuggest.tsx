import { useEffect, useRef, useState } from "react";
import { api, type RepoSuggestion } from "../api";

/** A text box for owner/repository that suggests the user's own repositories and GitHub search results. */
export default function RepoSuggest({
  value,
  onChange,
  onPick,
  autoFocus,
  disabled,
}: {
  value: string;
  onChange: (v: string) => void;
  onPick: (fullName: string) => void;
  autoFocus?: boolean;
  disabled?: boolean;
}) {
  const [items, setItems] = useState<RepoSuggestion[]>([]);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const [loading, setLoading] = useState(false);
  const [hasToken, setHasToken] = useState(true);
  const seq = useRef(0);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const id = ++seq.current;
    setLoading(true);
    const t = setTimeout(() => {
      api
        .suggestRepos(value)
        .then((r) => {
          if (id !== seq.current) return; // a newer query is on its way
          setItems(r.items);
          setHasToken(r.has_token);
          setActive(-1);
        })
        .catch(() => id === seq.current && setItems([]))
        .finally(() => id === seq.current && setLoading(false));
    }, value ? 250 : 0);
    return () => clearTimeout(t);
  }, [value, open]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => box.current && !box.current.contains(e.target as Node) && setOpen(false);
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  const choose = (r: RepoSuggestion) => {
    if (r.connected) return;
    onChange(r.full_name);
    setOpen(false);
    onPick(r.full_name);
  };

  const onKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setOpen(true);
      setActive((a) => Math.min(items.length - 1, a + 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => Math.max(-1, a - 1));
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (open && active >= 0 && items[active]) choose(items[active]);
      else if (value.includes("/")) {
        setOpen(false);
        onPick(value);
      }
    } else if (e.key === "Escape") {
      if (open) e.stopPropagation();
      setOpen(false);
    }
  };

  return (
    <div className="suggest" ref={box}>
      <input
        autoFocus={autoFocus}
        disabled={disabled}
        role="combobox"
        aria-expanded={open}
        aria-autocomplete="list"
        aria-controls="repo-suggest-list"
        placeholder="Search your repositories or type owner/repository"
        value={value}
        onFocus={() => setOpen(true)}
        onChange={(e) => {
          onChange(e.target.value);
          setOpen(true);
        }}
        onKeyDown={onKey}
      />
      {open && (
        <div className="suggest-list" id="repo-suggest-list" role="listbox">
          {loading && items.length === 0 && <div className="suggest-empty">Searching…</div>}
          {!loading && items.length === 0 && (
            <div className="suggest-empty">
              {value.trim().length < 3 && !hasToken
                ? "Type at least 3 letters to search GitHub. Save a GitHub token in Settings to see your own repositories here."
                : "No repository found. Type the full owner/repository and press Enter."}
            </div>
          )}
          {items.map((r, i) => {
            const [owner, name] = r.full_name.split("/");
            return (
              <button
                key={r.full_name}
                role="option"
                aria-selected={i === active}
                aria-disabled={r.connected}
                className={`suggest-item ${i === active ? "active" : ""} ${r.connected ? "connected" : ""}`}
                onMouseEnter={() => setActive(i)}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => choose(r)}
              >
                <span className="suggest-name">
                  <span className="muted">{owner}/</span>
                  <b>{name}</b>
                  {r.private && <span className="suggest-tag">private</span>}
                  {r.source === "yours" && !r.private && <span className="suggest-tag">yours</span>}
                </span>
                {r.connected ? <span className="suggest-sub">already connected</span> : r.description && <span className="suggest-sub">{r.description}</span>}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
