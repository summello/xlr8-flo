import { useCallback, useEffect, useState } from "react";

import { apiClient } from "../api/client";
import HelpTip from "../components/help/HelpTip";
import { MarkAllFailed, NotificationRow, SkeletonRows } from "../features/notifications/NotificationBell";
import { markAllRead, onAllRead, openNotification, syncUnread, useUnreadCount, type NotificationItem } from "../features/notifications/unread";
import ErrorReference from "../components/ui/ErrorReference";

const PAGE = 20;
const TABS = [
  ["all", "All"],
  ["unread", "Unread"],
] as const;
type Tab = (typeof TABS)[number][0];

type Loaded = { items: NotificationItem[]; next: string | null };

export default function NotificationsPage({ navigate }: { navigate: (href: string) => void }) {
  const unreadCount = useUnreadCount();
  const [tab, setTab] = useState<Tab>("all");
  const [data, setData] = useState<Loaded | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  const [more, setMore] = useState<"idle" | "busy" | "failed">("idle");
  const [announce, setAnnounce] = useState("");
  const [markFailed, setMarkFailed] = useState(false);

  useEffect(() => {
    let active = true;
    void apiClient
      .GET("/api/v1/notifications", { params: { query: { unread: tab === "unread", page_size: PAGE } } })
      .then(({ data: page }) => {
        if (!active) return;
        if (page) {
          syncUnread(page.unread_count);
          setData({ items: page.items, next: page.next_cursor });
        } else setFailed(true);
      })
      .catch(() => {
        if (active) setFailed(true);
      });
    return () => {
      active = false;
    };
  }, [tab, retry]);

  // From this page or from the bell in the header.
  useEffect(() => onAllRead(() => {
    const readAt = new Date().toISOString();
    setData((now) => now && (tab === "unread" ? { items: [], next: null } : { ...now, items: now.items.map((row) => ({ ...row, read_at: row.read_at ?? readAt })) }));
  }), [tab]);

  function select(next: Tab) {
    if (next === tab) return;
    setData(null);
    setFailed(false);
    setMore("idle");
    setTab(next);
  }

  async function loadMore() {
    if (!data?.next) return;
    setMore("busy");
    try {
      const { data: page } = await apiClient.GET("/api/v1/notifications", {
        params: { query: { unread: tab === "unread", page_size: PAGE, cursor: data.next } },
      });
      if (!page) return setMore("failed");
      setData((now) => now?.next === data.next ? { items: [...now!.items, ...page.items], next: page.next_cursor } : now);
      setAnnounce(`${page.items.length} more loaded`);
      setMore("idle");
    } catch {
      setMore("failed");
    }
  }

  const onOpenRow = useCallback(
    (item: NotificationItem) => {
      setData((now) =>
        now && { ...now, items: now.items.map((row) => (row.id === item.id && row.read_at === null ? { ...row, read_at: new Date().toISOString() } : row)) },
      );
      openNotification(item, navigate);
    },
    [navigate],
  );

  async function markAll() {
    setMarkFailed(false);
    if (!(await markAllRead())) setMarkFailed(true);
  }

  return (
    <section aria-label="Notification inbox" className="notification-page notification-card">
      <div className="notification-toolbar">
        <div aria-label="Notification views" className="notification-tabs" role="tablist">
          {TABS.map(([id, label], index) => (
            <button
              aria-controls="notification-panel"
              aria-selected={tab === id}
              id={`notification-tab-${id}`}
              key={id}
              onClick={() => select(id)}
              onKeyDown={(event) => {
                const next = event.key === "ArrowRight" || event.key === "ArrowLeft" ? TABS[(index + 1) % TABS.length] : undefined;
                if (!next) return;
                event.preventDefault();
                select(next[0]);
                document.getElementById(`notification-tab-${next[0]}`)?.focus();
              }}
              role="tab"
              tabIndex={tab === id ? 0 : -1}
              type="button"
            >
              {label}
            </button>
          ))}
        </div>
        <span className="notification-toolbar-end">
          <HelpTip term="notifications" />
          <a href="/settings/preferences#notifications">Notification Settings</a>
          <button aria-disabled={unreadCount === 0} onClick={() => { if (unreadCount > 0) void markAll(); }} type="button">Mark All as Read</button>
        </span>
      </div>
      {markFailed && <MarkAllFailed />}
      <p className="visually-hidden" role="status">{announce}</p>
      <div aria-labelledby={`notification-tab-${tab}`} id="notification-panel" role="tabpanel">
        {failed && (
          <div role="alert">
            <p>Notifications could not be loaded. Nothing was changed. Try again.</p>
            <button onClick={() => {
                setFailed(false);
                setData(null);
                setRetry((n) => n + 1);
              }} type="button">Try Again</button>
          <ErrorReference /></div>
        )}
        {!failed && !data && <SkeletonRows count={8} />}
        {data && data.items.length === 0 && (
          <p>{tab === "unread" ? "You're all caught up." : "No notifications yet. You'll see approvals, due dates and other updates here."}</p>
        )}
        {data && data.items.length > 0 && (
          <ul className="notification-list">
            {data.items.map((item) => (
              <NotificationRow item={item} key={item.id} onOpen={onOpenRow} />
            ))}
          </ul>
        )}
        {data?.next && (
          <button aria-busy={more === "busy"} disabled={more === "busy"} onClick={() => void loadMore()} type="button">
            Load More
          </button>
        )}
        {more === "failed" && <p role="alert">More notifications could not be loaded. Nothing was changed. Try again.<ErrorReference /></p>}
      </div>
    </section>
  );
}
