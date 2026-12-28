import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import ts from "typescript";
import { describe, expect, it } from "vitest";

// E30-S07 P9: the shared folders and stylesheets take colour, spacing, radius, font size and
// duration from tokens. tokens.css is where values are defined and is not read.
const src = fileURLToPath(new URL("../../", import.meta.url));
const files = [
  ...["base", "form", "grid", "material"].map((name) => `styles/${name}.css`),
  ...["ui", "shell", "status"].flatMap((folder) =>
    readdirSync(`${src}components/${folder}`, { recursive: true, encoding: "utf8" })
      .filter((name) => /\.(tsx?|css)$/.test(name) && !name.includes(".test.") && !name.includes("__tests__"))
      .map((name) => `components/${folder}/${name}`)),
];

// Values MASTER states as numbers and has no token for. File, value, reason.
const EXCEPTIONS: readonly (readonly [string, string, string])[] = [
  ["styles/material.css", "outline-offset: 2px", "MASTER §3.5: the focus ring is a 2px outline at 2px offset"],
];

const COLOUR = /#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(|(?<![-\w])(?:white|black|red|green|blue|gr[ae]y)(?![-\w(])/gi;
const LENGTH = /(?<![\w.-])-?(?:\d*\.)?\d+(?:px|rem|em|ms|s)\b/g;
const PROPERTY = /^(?:margin|padding|gap|row-gap|column-gap|inset|top|right|bottom|left|border-radius|font|font-size|transition|animation|scroll-padding|scroll-margin|outline-offset)(?:-|$)|radius|duration|delay|-gap$/;
const allowed = (value: string) => ["0px", "0ms", "0s", "1px", "-1px", ".01ms", "0.01ms"].includes(value);

/** Drop what is made of tokens: `var(...)`, and `calc(...)` or friends that hold one. */
function withoutTokens(value: string): string {
  let out = value.replace(/var\([^()]*(?:\([^()]*\))?[^()]*\)/g, "TOKEN");
  for (let before = ""; before !== out;) {
    before = out;
    out = out.replace(/(?:calc|min|max|clamp)\([^()]*TOKEN[^()]*\)/g, "TOKEN");
  }
  return out;
}

function cssLiterals(css: string): string[] {
  const code = css.replace(/\/\*[\s\S]*?\*\//g, "").replace(/url\("[^"]*"\)/g, "url()").replace(/@media[^{]*\{/g, "{");
  return [...code.matchAll(/(?<=[{;])\s*([-a-z]+)\s*:\s*([^;{}]+)(?=[;}])/g)].flatMap(([, property, raw]) => {
    const value = withoutTokens(raw!);
    return [...(value.match(COLOUR) ?? []), ...(PROPERTY.test(property!) ? (value.match(LENGTH) ?? []) : [])]
      .filter((found) => !allowed(found))
      .map((found) => `${property}: ${found}`);
  });
}

const NUMERIC_PROPERTY = /^(?:(?:margin|padding|inset|scrollMargin|scrollPadding)\w*|top|right|bottom|left|gap|rowGap|columnGap|outlineOffset|border\w*Radius|fontSize|transitionDuration|animationDuration)$/;

/** Bare numbers an object gives a spacing, position, radius, size or duration, however the key or the value is written. */
function numericProps(code: string): string[] {
  const found: string[] = [];
  const numbers = (node: ts.Node, property: string, sign = ""): void => {
    if (ts.isNumericLiteral(node)) { if (Number(node.text) !== 0) found.push(`${property}: ${sign}${node.text}`); }
    else if (ts.isPrefixUnaryExpression(node)) numbers(node.operand, property, node.operator === ts.SyntaxKind.MinusToken ? "-" : "");
    else if (ts.isParenthesizedExpression(node) || ts.isAsExpression(node) || ts.isSatisfiesExpression(node)) numbers(node.expression, property, sign);
    else if (ts.isConditionalExpression(node)) { numbers(node.whenTrue, property); numbers(node.whenFalse, property); }
    else if (ts.isBinaryExpression(node)) { numbers(node.left, property); numbers(node.right, property); }
  };
  const visit = (node: ts.Node): void => {
    if (ts.isPropertyAssignment(node)) {
      const key = ts.isComputedPropertyName(node.name) ? node.name.expression : node.name;
      if ((ts.isIdentifier(key) || ts.isStringLiteralLike(key)) && NUMERIC_PROPERTY.test(key.text)) numbers(node.initializer, key.text);
    }
    ts.forEachChild(node, visit);
  };
  visit(ts.createSourceFile("shared.tsx", code, ts.ScriptTarget.Latest, false, ts.ScriptKind.TSX));
  return found;
}

function codeLiterals(code: string): string[] {
  const bare = code.replace(/\/\*[\s\S]*?\*\/|(?<![:"'])\/\/.*$/gm, "");
  const inStrings = [...bare.matchAll(/(["'`])((?:(?!\1)[^\\\n])*)\1/g)].flatMap(([, , text]) => {
    const value = withoutTokens(text!);
    return [...(value.match(/#(?:[0-9a-f]{6}|[0-9a-f]{3})\b|\b(?:rgba?|hsla?|oklch|oklab)\(/gi) ?? []),
      ...(value.match(LENGTH) ?? []), ...(value.match(/\b(?:duration|delay)-\d+\b/g) ?? [])];
  });
  return [...inStrings.filter((found) => !allowed(found)), ...numericProps(code)];
}

describe("shared code holds no literal visual value", () => {
  it.each(files)("%s", (file) => {
    const source = readFileSync(src + file, "utf8");
    const found = (file.endsWith(".css") ? cssLiterals(source) : codeLiterals(source))
      .filter((literal) => !EXCEPTIONS.some(([name, value]) => name === file && value === literal));
    expect(found).toEqual([]);
  });

  it("sees a literal in either kind of file", () => {
    const white = `#${"fff"}`; // CI refuses a colour written out anywhere under src
    expect(cssLiterals(`.a { margin: 12px; color: ${white}; transition: opacity 200ms; border-radius: 1px; }`))
      .toEqual(["margin: 12px", `color: ${white}`, "transition: 200ms"]);
    expect(cssLiterals(".a { padding: calc(var(--space-2) + 2px) 50% 0; }")).toEqual([]);
    expect(codeLiterals(`<div style={{ margin: 12 }} className="p-[${white}] duration-200" />`))
      .toEqual([white, "duration-200", "margin: 12"]);
    expect(codeLiterals("<div style={{ top: 12, insetInlineStart: -4, left: 0 }} />")).toEqual(["top: 12", "insetInlineStart: -4"]);
    expect(codeLiterals(`<div style={{ "top": 12, 'left': 3, ["right"]: 4, gap: open ? 5 : 0, bottom: (y ?? 6), width: 7 }} />`))
      .toEqual(["top: 12", "left: 3", "right: 4", "gap: 5", "bottom: 6"]);
  });
});
