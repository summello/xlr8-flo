import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/client", () => ({ apiClient: { GET: vi.fn(), POST: vi.fn() } }));

import NotificationBell, { NotificationRow } from "./NotificationBell";
import { markedAll, markedOne, resetUnread, syncUnread, useUnreadCount, type NotificationItem } from "./unread";

const item = (read_at: string | null): NotificationItem => ({
  created_at: "2026-12-09T10:00:00Z",
  event: "approval.requested",
  id: "11111111-1111-4111-8111-111111111111",
  link: "/approvals",
  read_at,
  reference: "REQ-0001",
  title: "Approval requested",
});

const bell = () => renderToStaticMarkup(<NotificationBell navigate={() => {}} routePath="/" />);
const Probe = () => <span>{useUnreadCount()}</span>;
const counted = () => renderToStaticMarkup(<Probe />);

beforeEach(resetUnread);

describe("bell (P1)", () => {
  it("is named Notifications with no badge at 0", () => {
    const html = bell();
    expect(html).toContain('aria-label="Notifications"');
    expect(html).not.toContain("notification-badge");
  });
  it("names the unread count and shows the number as text", () => {
    syncUnread(3);
    const html = bell();
    expect(html).toContain('aria-label="Notifications, 3 unread"');
    expect(html).toMatch(/notification-badge[^>]*>3</);
  });
  it("caps the badge at 9+", () => {
    syncUnread(12);
    expect(bell()).toMatch(/notification-badge[^>]*>9\+</);
  });
  it("starts closed", () => {
    expect(bell()).toContain('aria-expanded="false"');
  });
});

describe("row (P2)", () => {
  it("an unread row carries a dot and the text Unread", () => {
    const html = renderToStaticMarkup(<NotificationRow item={item(null)} onOpen={() => {}} />);
    expect(html).toContain("notification-dot");
    expect(html).toContain(">Unread<");
    expect(html).toContain("notification-unread");
  });
  it("a read row has neither", () => {
    const html = renderToStaticMarkup(<NotificationRow item={item("2026-12-09T11:00:00Z")} onOpen={() => {}} />);
    expect(html).not.toContain("Unread");
    expect(html).not.toContain('class="notification-dot"');
  });
  it("an unsafe link is a button with no href at all", () => {
    const html = renderToStaticMarkup(<NotificationRow item={{ ...item(null), link: "//evil.example" }} onOpen={() => {}} />);
    expect(html).not.toContain("evil.example");
    expect(html).not.toContain("href=");
    expect(html).toContain("<button");
  });
});

describe("local counts (P5b)", () => {
  it("mark-read is count - 1 (floor 0) and mark-all is 0", () => {
    syncUnread(2);
    markedOne();
    expect(counted()).toContain(">1<");
    markedOne();
    markedOne();
    expect(counted()).toContain(">0<");
    syncUnread(5);
    markedAll();
    expect(counted()).toContain(">0<");
  });
});

describe("tokens only", () => {
  it("the notification styles hold no colour literal and no raw size", () => {
    const css = readFileSync(fileURLToPath(new URL("../../styles/base.css", import.meta.url)), "utf8");
    const block = css.slice(css.indexOf("/* E24-S01"));
    expect(block.length).toBeGreaterThan(500);
    expect(block).not.toMatch(/#[0-9a-fA-F]{3,8}\b|\b(?:rgb|hsl|oklch)a?\(/);
    expect(block).not.toMatch(/(?<![\w.-])(?!1px\b|2px\b)\d+(?:\.\d+)?(?:px|rem|em|ms)\b/);
  });
});
