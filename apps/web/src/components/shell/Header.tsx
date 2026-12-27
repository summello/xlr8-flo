import { List, MagnifyingGlass } from "@phosphor-icons/react";
import type { RefObject } from "react";

import AccountMenu from "../../features/auth/AccountMenu";
import NotificationBell from "../../features/notifications/NotificationBell";

import Breadcrumbs, { type Breadcrumb } from "./Breadcrumbs";

type HeaderProps = {
  administrator: boolean;
  breadcrumbs: readonly Breadcrumb[];
  mobileTriggerRef: RefObject<HTMLButtonElement | null>;
  onNavigate: (href: string) => void;
  onOpenCommandMenu: () => void;
  onOpenMobileNavigation: () => void;
  onOpenTour: (returnFocusTo: HTMLElement | null) => void;
  routePath: string;
};

export default function Header({
  administrator,
  breadcrumbs,
  mobileTriggerRef,
  onNavigate,
  onOpenCommandMenu,
  onOpenMobileNavigation,
  onOpenTour,
  routePath,
}: HeaderProps) {
  return (
    <header aria-label="Application header" className="app-header">
      <button
        aria-label="Open navigation"
        className="icon-button mobile-navigation-trigger"
        onClick={onOpenMobileNavigation}
        ref={mobileTriggerRef}
        type="button"
      >
        <List aria-hidden="true" weight="regular" />
      </button>
      <Breadcrumbs items={breadcrumbs} onNavigate={onNavigate} />
      {/* Named by attribute: below 768px the words are hidden and the button had no name. */}
      <button aria-label="Search or run a command" className="command-trigger" onClick={onOpenCommandMenu} type="button">
        <MagnifyingGlass aria-hidden="true" weight="regular" />
        <span>Search or run a command</span>
        <kbd aria-label="Command K or Control K">⌘K</kbd>
      </button>
      <NotificationBell navigate={onNavigate} routePath={routePath} />
      <AccountMenu administrator={administrator} navigate={onNavigate} onOpenTour={onOpenTour} />
    </header>
  );
}
