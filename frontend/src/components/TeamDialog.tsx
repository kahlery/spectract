import { useEffect } from "react";
import { IconUsers } from "./icons";

const TEAM = ["Oguzhan Canbay", "Eren Yamak", "Nihansu Padem", "Mehmet Sencer Yarali", "Selin Alpdogan", "Berkay Aslan", "Emir Metin Tadli"];

function initials(name: string) {
  const parts = name.split(" ");
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

export default function TeamDialog({ onClose }: { onClose: () => void }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div className="scrim" onMouseDown={onClose}>
      <div className="dialog" role="dialog" aria-modal="true" aria-labelledby="team-title" onMouseDown={(e) => e.stopPropagation()}>
        <div className="row">
          <span className="dialog-icon">
            <IconUsers />
          </span>
          <div style={{ flex: 1 }}>
            <h2 id="team-title">Spectract Group</h2>
            <div className="small muted">Group 4 · Heilbronn</div>
          </div>
          <button onClick={onClose} aria-label="Close">
            Close
          </button>
        </div>
        <div className="dialog-project">
          <div className="small muted">Industry Project 05 · Siemens AG</div>
          <div className="bold" style={{ marginTop: 2 }}>
            Judge or Trust? How Humans Stay the Decision Makers in Spec-Driven AI Development
          </div>
          <p className="soft small" style={{ marginTop: 8 }}>
            Spectract tells reviewers which artifacts of an AI-generated merge request need human judgment and which are backed by evidence
            it reproduced itself.
          </p>
        </div>
        <div className="small muted">Team</div>
        <div className="team-grid">
          {TEAM.map((name) => (
            <div key={name} className="team-member">
              <span className="avatar">{initials(name)}</span>
              <span>{name}</span>
            </div>
          ))}
        </div>
        <div className="small muted">MIT licence</div>
      </div>
    </div>
  );
}
