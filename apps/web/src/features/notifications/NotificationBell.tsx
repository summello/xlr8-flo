import { Bell, XCircle } from "@phosphor-icons/react";
import { useCallback, useEffect, useId, useRef, useState } from "react";

import { apiClient } from "../../api/client";
import Surface from "../../components/ui/Surface";
import { formatDateTime } from "../../lib/format";
import {
  markAllRead,
  openNotification,
  refreshUnread,
  safeLink,
  syncUnread,
  useUnreadCount,
  type NotificationItem,
} from "./unread";
import ErrorReference from "../../components/ui/ErrorReference";

export function SkeletonRows({ count }: { count: number }) {
  return (
    <div aria-label="Loading notifications" className="notification-skeleton" role="status">
      {Array.from({ length: count }, (_, i) => (
        <span className="notification-skeleton-row" key={i} />
      ))}
    </div>
  );
}

export function MarkAllFailed() {
  return (
    <p className="notification-alert" role="alert">
      <XCircle aria-hidden="true" weight="regular" />
      Notifications were not marked as read. Nothing was changed. Try again.
    <ErrorReference /></p>
  );
}

export function NotificationRow({ item, onOpen }: { item: NotificationItem; onOpen: (item: NotificationItem) => void }) {
  const unread = item.read_at === null;
  const body = (
    <>
      <span className="notification-dot-slot">
        {unread && (
          <>
            <span aria-hidden="true" className="notification-dot" />
            <span className="visually-hidden">Unread</span>
          </>
        )}
      </span>
      <span className="notification-text">
        <span className={unread ? "notification-title notification-unread" : "notification-title"}>{item.title}</span>
        {item.reference && <span className="notification-meta">{item.reference}</span>}
        <time className="notification-meta" dateTime={item.created_at}>
          {formatDateTime(item.created_at)}
        </time>
      </span>
    </>
  );
  return (
    <li>
      {safeLink(item.link) ? (
        <a
          className="notification-row"
          href={item.link}
          onClick={(event) => {
            if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            onOpen(item);
          }}
        >
          {body}
        </a>
      ) : (
        // An unsafe link has no browser navigation target at all: the row only marks read.
        <button className="notification-row" onClick={() => onOpen(item)} type="button">
          {body}
        </button>
      )}
    </li>
  );
}

type Panel = { state: "loading" } | { state: "error" } | { state: "ready"; items: NotificationItem[] };

export default function NotificationBell({
  navigate,
  routePath,
}: {
  navigate: (href: string) => void;
  routePath: string;
}) {
  const count = useUnreadCount();
  const [open, setOpen] = useState(false);
  const [panel, setPanel] = useState<Panel>({ state: "loading" });
  const [retry, setRetry] = useState(0);
  const [markFailed, setMarkFailed] = useState(false);
  const [marked, setMarked] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const headingId = useId();

  // P4: no timer. Mount, route change and tab-visible, throttled to once per 60 s inside refreshUnread.
  useEffect(() => {
    void refreshUnread();
  }, [routePath]);
  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState === "visible") void refreshUnread();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, []);

  useEffect(() => {
    if (!open) return;
    let active = true;
    void apiClient
      .GET("/api/v1/notifications", { params: { query: { page_size: 10 } } })
      .then(({ data }) => {
        if (!active) return;
        if (data) {
          syncUnread(data.unread_count);
          setPanel({ state: "ready", items: data.items });
        } else setPanel({ state: "error" });
      })
      .catch(() => {
        if (active) setPanel({ state: "error" });
      });
    return () => {
      active = false;
    };
  }, [open, retry]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setOpen(false);
      trigger.current?.focus();
    };
    const onDown = (event: PointerEvent) => {
      if (event.target instanceof Node && !root.current?.contains(event.target)) setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onDown);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onDown);
    };
  }, [open]);

  const onOpenRow = useCallback(
    (item: NotificationItem) => {
      setPanel((now) =>
        now.state === "ready"
          ? { state: "ready", items: now.items.map((row) => (row.id === item.id && row.read_at === null ? { ...row, read_at: new Date().toISOString() } : row)) }
          : now,
      );
      setOpen(false);
      openNotification(item, navigate);
    },
    [navigate],
  );

  async function markAll() {
    setMarkFailed(false);
    if (!(await markAllRead())) return setMarkFailed(true);
    setMarked("All notifications marked as read.");
    const readAt = new Date().toISOString();
    setPanel((now) =>
      now.state === "ready" ? { state: "ready", items: now.items.map((row) => ({ ...row, read_at: row.read_at ?? readAt })) } : now,
    );
  }

  return (
    <div
      className="notification-bell"
      onBlur={(event) => {
        // Tab past View All: close without moving focus (MASTER §8).
        if (open && event.relatedTarget instanceof Node && !root.current?.contains(event.relatedTarget)) setOpen(false);
      }}
      ref={root}
    >
      <button
        aria-controls={open ? panelId : undefined}
        aria-expanded={open}
        aria-label={count > 0 ? `Notifications, ${count} unread` : "Notifications"}
        className="icon-button notification-trigger"
        onClick={() => {
          if (!open) {
            setPanel({ state: "loading" });
            setMarkFailed(false);
          }
          setOpen((now) => !now);
        }}
        ref={trigger}
        type="button"
      >
        <Bell aria-hidden="true" weight="regular" />
        {count > 0 && (
          <span aria-hidden="true" className="notification-badge">
            {count > 9 ? "9+" : count}
          </span>
        )}
      </button>
      {open && (
        <Surface aria-labelledby={headingId} as="section" className="notification-panel" id={panelId} shadow="lg" tabIndex={-1}>
          <h2 id={headingId}>Notifications</h2>
          {markFailed && <MarkAllFailed />}
          <p className="visually-hidden" role="status">{marked}</p>
          {panel.state === "loading" && <SkeletonRows count={3} />}
          {panel.state === "error" && (
            <div role="alert">
              <p>Notifications could not be loaded. Nothing was changed. Try again.</p>
              <button onClick={() => {
                  setPanel({ state: "loading" });
                  setRetry((n) => n + 1);
                }} type="button">Try Again</button>
            <ErrorReference /></div>
          )}
          {panel.state === "ready" && panel.items.length === 0 && <p>No notifications yet.</p>}
          {panel.state === "ready" && panel.items.length > 0 && (
            <ul className="notification-list">
              {panel.items.map((item) => (
                <NotificationRow item={item} key={item.id} onOpen={onOpenRow} />
              ))}
            </ul>
          )}
          
          <div className="notification-footer">
            <button aria-disabled={count === 0 || panel.state === "loading"} onClick={() => { if (count > 0 && panel.state !== "loading") void markAll(); }} type="button">Mark All as Read</button>
            <a href="/notifications" onClick={(event) => { event.preventDefault(); setOpen(false); navigate("/notifications"); }}>View All</a>
          </div>
        </Surface>
      )}
    </div>
  );
}
