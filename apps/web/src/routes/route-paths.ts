import { LEGAL_PATHS } from "../features/legal/legal";

export const ROUTE_PATHS = [
  "/",
  "/organization",
  "/administration",
  "/operator/graduation",
  "/admin/approval-workflows",
  "/admin/vendor-questionnaires",
  "/admin/sending-domain",
  "/projects",
  "/projects/new",
  "/budget",
  "/reporting",
  "/reporting/mine",
  "/reporting/exports",
  "/requisitions",
  "/requisitions/new",
  "/approvals",
  "/approvals/availability",
  "/vendors",
  "/vendors/new",
  "/sourcing",
  "/sourcing/rfqs",
  "/sourcing/rfqs/new",
  "/purchase-orders",
  "/purchase-orders/new",
  "/assets",
  "/search",
  "/notifications",
  "/bin",
  "/settings/preferences",
  "/settings/data-export",
  "/settings/ai-assistants",
  "/help/keyboard",
  "/views/archive",
  "/_dev/status-gallery",
  "/_dev/tag-swatches",
  "/_dev/grid",
  "/_dev/forms",
] as const;

export type RoutePath = (typeof ROUTE_PATHS)[number];

// Every screen the app can show, matched from here by __root.tsx (E30-S07 P2): a new screen
// is added to one of these lists, and the UI review report then needs a row for it.
export const RESET_PATHS: readonly string[] = ["/forgot-password", "/reset"];
// E30-S10 P1: like /forgot-password, these need no session; the screen itself asks who is there.
export const SIGNUP_PATHS: readonly string[] = ["/sign-up", "/sign-up/verify", "/sign-up/company", "/verify"];
export const AUTH_PATHS: readonly string[] = [...RESET_PATHS, ...SIGNUP_PATHS, "/invite", "/sign-in", "/sign-in/mfa", "/sign-in/mfa/enroll", "/sign-in/organization"];
export const STATUS_PATH = "/status";
export const CONNECT_PATH = "/connect-assistant";

// Screens under a record. Ones listed here render inside the shell, except the invitation link.
export const INVITE_PATTERN = "/invite/:token";
export const DYNAMIC_PATTERNS = {
  workflow: "/admin/approval-workflows/:id",
  project: "/projects/:id",
  dashboard: "/projects/:id/dashboard",
  requisition: "/requisitions/:id",
  requisitionEdit: "/requisitions/:id/edit",
  requisitionResubmit: "/requisitions/:id/resubmit",
  requisitionAmend: "/requisitions/:id/amend",
  requisitionAmendReview: "/requisitions/:id/amend/review",
  vendor: "/vendors/:id",
  vendorEdit: "/vendors/:id/edit",
  po: "/purchase-orders/:id",
  poIssue: "/purchase-orders/:id/issue",
  poVendorCopy: "/purchase-orders/:id/vendor-copy",
  poChange: "/purchase-orders/:id/changes/:number",
  poEdit: "/purchase-orders/:id/edit",
  rfq: "/sourcing/rfqs/:id",
  rfqComparison: "/sourcing/rfqs/:id/comparison",
  rfqAward: "/sourcing/rfqs/:id/award",
  rfqEvaluation: "/sourcing/rfqs/:id/evaluation",
  rfqEdit: "/sourcing/rfqs/:id/edit",
  rfqAmend: "/sourcing/rfqs/:id/amend",
  reportingUnit: "/reporting/units/:id",
  reportingProject: "/reporting/projects/:id",
  adminUser: "/admin/users/:user",
} as const;

const PARAMETERS: Record<string, string> = { ":id": "([0-9a-f-]{36})", ":number": "([1-9][0-9]*)", ":user": "([^/]+)", ":token": "[^/]+" };

export const pathPattern = (path: string) => new RegExp(`^${path.replace(/:[a-z]+/g, name => PARAMETERS[name]!)}$`);

export const ALL_ROUTES: readonly string[] = [...new Set<string>([
  ...ROUTE_PATHS, ...AUTH_PATHS, ...LEGAL_PATHS, STATUS_PATH, CONNECT_PATH, INVITE_PATTERN, ...Object.values(DYNAMIC_PATTERNS),
])];
