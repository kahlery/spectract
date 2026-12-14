import { useEffect, useRef, useState } from "react";
import { api, type User } from "../api";

export default function UserMenu({ user, side = false }: { user: User; side?: boolean }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => ref.current && !ref.current.contains(e.target as Node) && setOpen(false);
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const initials = (user.name || user.email)
    .split(/[\s@.]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((p) => p[0].toUpperCase())
    .join("");

  const signOut = async () => {
    await api.logout().catch(() => undefined);
    window.location.hash = "#/";
    window.location.reload();
  };

  return (
    <div className="picker" ref={ref}>
      {side ? (
        <button className={`side-item ${open ? "open" : ""}`} onClick={() => setOpen(!open)} aria-expanded={open} aria-label="Account" title={user.email}>
          <span className="side-avatar">{initials}</span>
        </button>
      ) : (
        <button className="user-button" onClick={() => setOpen(!open)} aria-expanded={open} title={user.email} aria-label="Account">
          {initials}
        </button>
      )}
      {open && (
        <div className={`popover${side ? " side-pop" : ""}`} role="dialog" aria-label="Account" style={{ width: 280 }}>
          <div style={{ padding: "4px 8px" }}>
            <div className="bold">{user.name}</div>
            <div className="small muted">{user.email}</div>
            {user.is_admin && <div className="small muted">Administrator</div>}
            {user.is_demo && <div className="small muted">Demo account · shared, read-mostly</div>}
          </div>
          {user.is_demo ? (
            <a className="popover-item" href="#/settings" onClick={() => setOpen(false)}>
              About the demo
            </a>
          ) : (
            <a className="popover-item" href="#/settings" onClick={() => setOpen(false)}>
              Keys and repositories
            </a>
          )}
          <button className="popover-item" onClick={signOut}>
            Sign out
          </button>
        </div>
      )}
    </div>
  );
}
