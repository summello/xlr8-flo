import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import {
  initializeTheme,
  setThemePreference,
  THEME_STORAGE_KEY,
} from "./theme";

function fakeRoot() {
  const attributes = new Map<string, string>();
  return {
    attributes,
    removeAttribute(name: string) {
      attributes.delete(name);
    },
    setAttribute(name: string, value: string) {
      attributes.set(name, value);
    },
  };
}

function fakeStorage() {
  const values = new Map<string, string>();
  return {
    getItem(key: string) {
      return values.get(key) ?? null;
    },
    removeItem(key: string) {
      values.delete(key);
    },
    setItem(key: string, value: string) {
      values.set(key, value);
    },
  };
}

describe("theme preference", () => {
  it("applies an explicit stored theme from a same-origin script in the head before the app module loads", () => {
    const index = readFileSync(fileURLToPath(new URL("../../index.html", import.meta.url)), "utf8");
    const script = readFileSync(
      fileURLToPath(new URL("../../public/theme-init.js", import.meta.url)),
      "utf8",
    );
    const tag = index.indexOf('<script src="/theme-init.js"></script>');
    const appModule = index.indexOf('<script type="module" src="/src/main.tsx"></script>');

    expect(script).toContain('localStorage.getItem("xlr8flo.theme")');
    expect(script).toContain('document.documentElement.setAttribute("data-theme", theme)');
    expect(tag, "index.html must load /theme-init.js").toBeGreaterThan(-1);
    expect(tag, "theme script must run before the app module").toBeLessThan(appModule);
  });

  it("has no inline script and loads theme-init.js as a plain blocking classic script (CSP script-src 'self')", () => {
    const index = readFileSync(fileURLToPath(new URL("../../index.html", import.meta.url)), "utf8");
    const tags = [...index.matchAll(/<script\b([^>]*)>/gi)].map((m) => m[1]!);

    expect(tags.filter((attrs) => !/\bsrc\s*=/i.test(attrs)), "inline <script> is blocked by the CSP").toEqual([]);
    const init = tags.find((attrs) => /\/theme-init\.js/.test(attrs));
    expect(init, "theme-init.js tag missing").toBeDefined();
    expect(init).not.toMatch(/\b(defer|async|type)\b/i);
  });

  it("persists an explicit preference and restores it on reload", () => {
    const storage = fakeStorage();
    const firstRoot = fakeRoot();

    setThemePreference("dark", firstRoot, storage);

    expect(firstRoot.attributes.get("data-theme")).toBe("dark");
    expect(storage.getItem(THEME_STORAGE_KEY)).toBe("dark");

    const reloadedRoot = fakeRoot();
    expect(initializeTheme(reloadedRoot, storage)).toBe("dark");
    expect(reloadedRoot.attributes.get("data-theme")).toBe("dark");
  });

  it("uses the unstamped system state when no valid preference is stored", () => {
    const storage = fakeStorage();
    storage.setItem(THEME_STORAGE_KEY, "sepia");
    const root = fakeRoot();
    root.setAttribute("data-theme", "dark");

    expect(initializeTheme(root, storage)).toBe("system");
    expect(root.attributes.has("data-theme")).toBe(false);
  });

  it("removes persisted state when system preference is selected", () => {
    const storage = fakeStorage();
    const root = fakeRoot();
    setThemePreference("light", root, storage);

    setThemePreference("system", root, storage);

    expect(root.attributes.has("data-theme")).toBe(false);
    expect(storage.getItem(THEME_STORAGE_KEY)).toBeNull();
  });

  it("renders correctly when storage access throws", () => {
    const unavailableStorage = {
      getItem(): string | null {
        throw new Error("blocked");
      },
      removeItem(): void {
        throw new Error("blocked");
      },
      setItem(): void {
        throw new Error("blocked");
      },
    };
    const root = fakeRoot();

    expect(() => setThemePreference("light", root, unavailableStorage)).not.toThrow();
    expect(root.attributes.get("data-theme")).toBe("light");

    expect(initializeTheme(root, unavailableStorage)).toBe("system");
    expect(root.attributes.has("data-theme")).toBe(false);
  });
});
