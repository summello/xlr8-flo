import { Fragment, useCallback, useEffect, useRef, useState } from "react";

import Screens from "./sign-in";
import Reset from "../features/auth/Reset";
import SignUp from "../features/auth/SignUp";
import NotFound from "../components/shell/NotFound";
import Unbuilt from "../components/shell/Unbuilt";
import InviteScreen from "./invite";
import StatusPage from "./status";
import LegalPage from "../features/legal/LegalPage";
import { LEGAL_PATHS } from "../features/legal/legal";
import { AUTH_PATHS, CONNECT_PATH, DYNAMIC_PATTERNS, INVITE_PATTERN, pathPattern, RESET_PATHS, SIGNUP_PATHS, STATUS_PATH } from "./route-paths";
import { destination, probe, safeReturn, organizationName } from "../features/auth/api";
import { apiClient } from "../api/client";

import AppShell, { type Features, type ShellRoute } from "../components/shell/AppShell";
import type { Phase } from "../components/command/registry";
import { LeavingPage } from "../lib/leaving";
import FormGallery from "./_dev/form-gallery";
import GridGallery from "./_dev/grid-gallery";
import StatusGallery from "./_dev/status-gallery";
import TagSwatchGallery from "./_dev/tag-swatches";
import EffectiveAccessExplorer from "./admin/users/$id";
import ProjectList from "./projects/list";
import NewProject from "./projects/new";
import WorkflowList from "./admin/approval-workflows/list";
import WorkflowBuilder from "./admin/approval-workflows/[id]";
import VendorQuestionnaires from "./admin/vendor-questionnaires";
import SendingDomain from "./admin/sending-domain";
import GraduationPage from "./operator/graduation";
import ProjectDetail from "./projects/detail";
import Dashboard from "./projects/dashboard";
import BudgetOverview from "./budget";
import ReportingDashboard from "./reporting";
import Home from "./home";
import { MINE_LABEL } from "../components/reporting/model";
import ReportExports from "./reporting/exports";
import ApprovalInbox from "./approvals/inbox";
import ApprovalAvailability from "./approvals/availability";
import RequisitionList from "./requisitions/list";
import NewRequisition from "./requisitions/new";
import EditRequisition from "./requisitions/edit";
import ResubmitRequisition from "./requisitions/resubmit";
import AmendRequisition from "./requisitions/amend";
import AmendReview from "./requisitions/amend-review";
import RequisitionDetail from "./requisitions/detail";
import VendorList from "./vendors/list";
import SearchPage from "./search";
import NotificationsPage from "./notifications";
import DataExport from "./settings/data-export";
import AiAssistants from "./settings/ai-assistants";
import AssistantsCard from "../features/assistants/AssistantsCard";
import ConnectAssistant from "../features/assistants/ConnectAssistant";
import Bin from "./bin";
import PreferencesPage from "./settings/preferences";
import VendorDetail from "./vendors/detail";
import NewVendor from "./vendors/new";
import EditVendor from "./vendors/edit";
import PurchaseOrderList from "./purchase-orders/list";
import PurchaseOrderDetail from "./purchase-orders/detail";
import PurchaseOrderVendorCopy from "./purchase-orders/vendor-copy";
import PurchaseOrderChange from "./purchase-orders/changes";
import PurchaseOrderIssued from "./purchase-orders/issue";
import EditPurchaseOrder from "./purchase-orders/edit";
import NewPurchaseOrders from "./purchase-orders/new";
import RfqList from "./sourcing/rfqs/list";
import RfqDetail from "./sourcing/rfqs/detail";
import RfqComparison from "./sourcing/rfqs/comparison";
import NewRfq from "./sourcing/rfqs/new";
import EditRfq from "./sourcing/rfqs/$id.edit";
import AmendRfq from "./sourcing/rfqs/$id.amend";
import RfqAward from "./sourcing/rfqs/$id.award";
import RfqEvaluation from "./sourcing/rfqs/$id.evaluation";
import { confirmLeave, consumeRestoring, installHistoryIndex, settlePop } from "../lib/navigation-guard";
import type { Project } from "../components/projects/api";
import type { RoutePath } from "./route-paths";
import { recordNoAnswer, recordResponse } from "../lib/support";
import ErrorReference from "../components/ui/ErrorReference";
import { NEUTRAL_TITLE, NOT_FOUND_TITLE, setPageTitle } from "../lib/page-title";
import { noticeRefusedWrite, useReadOnly } from "../lib/read-only";
import ReadOnlyOrganization from "../components/shell/ReadOnlyOrganization";

type RouteDefinition = {
  activeHref: string;
  description: string;
  hierarchy: readonly (readonly [string, string])[];
  phase: Phase;
  title: string;
};

// Shown until the signed-in organization's own name has loaded. A trail names only what the address says.
const ORGANIZATION = ["/organization", "Organization"] as const;
const WORKFLOW_PATH = pathPattern(DYNAMIC_PATTERNS.workflow);
const PROJECT_PATH = pathPattern(DYNAMIC_PATTERNS.project);
const DASHBOARD_PATH = pathPattern(DYNAMIC_PATTERNS.dashboard);
const REQUISITION_PATH = pathPattern(DYNAMIC_PATTERNS.requisition);
const REQUISITION_EDIT_PATH = pathPattern(DYNAMIC_PATTERNS.requisitionEdit);
const REQUISITION_RESUBMIT_PATH = pathPattern(DYNAMIC_PATTERNS.requisitionResubmit);
const REQUISITION_AMEND_PATH = pathPattern(DYNAMIC_PATTERNS.requisitionAmend);
const REQUISITION_AMEND_REVIEW_PATH = pathPattern(DYNAMIC_PATTERNS.requisitionAmendReview);
const VENDOR_PATH = pathPattern(DYNAMIC_PATTERNS.vendor);
const VENDOR_EDIT_PATH = pathPattern(DYNAMIC_PATTERNS.vendorEdit);
const PO_PATH = pathPattern(DYNAMIC_PATTERNS.po);
const PO_ISSUE_PATH = pathPattern(DYNAMIC_PATTERNS.poIssue);
const PO_VENDOR_COPY_PATH = pathPattern(DYNAMIC_PATTERNS.poVendorCopy);
const PO_CHANGE_PATH = pathPattern(DYNAMIC_PATTERNS.poChange);
const PO_EDIT_PATH = pathPattern(DYNAMIC_PATTERNS.poEdit);
const RFQ_PATH = pathPattern(DYNAMIC_PATTERNS.rfq);
const RFQ_COMPARISON_PATH = pathPattern(DYNAMIC_PATTERNS.rfqComparison);
const RFQ_AWARD_PATH = pathPattern(DYNAMIC_PATTERNS.rfqAward);
const RFQ_EVALUATION_PATH = pathPattern(DYNAMIC_PATTERNS.rfqEvaluation);
const RFQ_EDIT_PATH = pathPattern(DYNAMIC_PATTERNS.rfqEdit);
const RFQ_AMEND_PATH = pathPattern(DYNAMIC_PATTERNS.rfqAmend);
const REPORTING_UNIT_PATH = pathPattern(DYNAMIC_PATTERNS.reportingUnit);
const REPORTING_PROJECT_PATH = pathPattern(DYNAMIC_PATTERNS.reportingProject);
const ADMIN_USER_PATH = pathPattern(DYNAMIC_PATTERNS.adminUser);

const ROUTES: Readonly<Record<RoutePath, RouteDefinition>> = {
  "/": {
    activeHref: "/",
    description: "Your key figures and saved reports. Choose Customise to change what shows here.",
    hierarchy: [ORGANIZATION, ["/", "Home"]],
    phase: "plan",
    title: "Home",
  },
  "/organization": {
    activeHref: "/organization",
    description: "Organization screens are not available yet.",
    hierarchy: [ORGANIZATION],
    phase: "foundation",
    title: "Organization",
  },
  "/admin/approval-workflows": { activeHref: "/administration", description: "Versioned approval workflows", hierarchy: [ORGANIZATION, ["/admin/approval-workflows", "Approval Workflows"]], phase: "foundation", title: "Approval Workflows" },
  "/admin/vendor-questionnaires": { activeHref: "/administration", description: "Versioned onboarding questionnaires for new vendors", hierarchy: [ORGANIZATION, ["/administration", "Administration"], ["/admin/vendor-questionnaires", "Vendor Questionnaires"]], phase: "foundation", title: "Vendor Questionnaires" },
 "/admin/sending-domain": { activeHref: "/administration", description: "Can purchase orders be delivered?", hierarchy: [ORGANIZATION, ["/administration", "Administration"], ["/admin/sending-domain", "Sending Domain"]], phase: "foundation", title: "Sending Domain" },
  // Rendered without AppShell (below): no tenant navigation reaches or names it.
  "/operator/graduation": { activeHref: "/operator/graduation", description: "Operator view across all tenants.", hierarchy: [["/operator/graduation", "Graduation Triggers"]], phase: "foundation", title: "Graduation Triggers" },
  "/administration": {
    activeHref: "/administration",
    description: "Set up how work flows in your organization.",
    hierarchy: [ORGANIZATION, ["/administration", "Administration"]],
    phase: "foundation",
    title: "Administration",
  },
  "/projects": {
    activeHref: "/projects",
    description: "Search, filter and manage capital projects.",
    hierarchy: [ORGANIZATION, ["/projects", "Projects"]],
    phase: "plan",
    title: "Projects",
  },
  "/projects/new": {
    activeHref: "/projects",
    description: "Create a project and submit it for approval.",
    hierarchy: [ORGANIZATION, ["/projects", "Projects"], ["/projects/new", "Create"]],
    phase: "plan",
    title: "Create project",
  },
  "/budget": {
    activeHref: "/budget",
    description: "Organization and unit budgets, grouped by currency.",
    hierarchy: [ORGANIZATION, ["/budget", "Budget"]],
    phase: "plan",
    title: "Budget",
  },
  "/reporting": {
    activeHref: "/reporting",
    description: "Organisation key figures, movement over time and business units.",
    hierarchy: [ORGANIZATION, ["/reporting", "Reporting"]],
    phase: "plan",
    title: "Executive Dashboard",
  },
  "/reporting/mine": {
    activeHref: "/reporting",
    description: "Key figures and movement for the projects you can read.",
    hierarchy: [ORGANIZATION, ["/reporting", "Reporting"], ["/reporting/mine", MINE_LABEL]],
    phase: "plan",
    title: MINE_LABEL,
  },
  "/reporting/exports": {
    activeHref: "/reporting",
    description: "Reports you ran in the background.",
    hierarchy: [ORGANIZATION, ["/reporting", "Reporting"], ["/reporting/exports", "Your exports"]],
    phase: "plan",
    title: "Your exports",
  },
  "/requisitions": {
    activeHref: "/requisitions",
    description: "Raise, track and withdraw requisitions.",
    hierarchy: [ORGANIZATION, ["/requisitions", "Requisitions"]],
    phase: "demand",
    title: "Requisitions",
  },
  "/requisitions/new": {
    activeHref: "/requisitions",
    description: "Raise a requisition, check its funds and submit it for approval.",
    hierarchy: [ORGANIZATION, ["/requisitions", "Requisitions"], ["/requisitions/new", "New Requisition"]],
    phase: "demand",
    title: "New Requisition",
  },
  "/approvals": {
    activeHref: "/approvals",
    description: "Decide the approvals waiting on you.",
    hierarchy: [ORGANIZATION, ["/approvals", "Approvals"]],
    phase: "demand",
    title: "Approval Inbox",
  },
  "/approvals/availability": {
    activeHref: "/approvals",
    description: "Pass your approvals to a colleague while you are away.",
    hierarchy: [ORGANIZATION, ["/approvals", "Approvals"], ["/approvals/availability", "Availability"]],
    phase: "demand",
    title: "Approval Availability",
  },
  "/vendors": {
    activeHref: "/vendors",
    description: "Find vendors, check who may be used here, and keep their documents current.",
    hierarchy: [ORGANIZATION, ["/vendors", "Vendors"]],
    phase: "commit",
    title: "Vendors",
  },
  "/vendors/new": {
    activeHref: "/vendors",
    description: "Ask for a new vendor to be approved.",
    hierarchy: [ORGANIZATION, ["/vendors", "Vendors"], ["/vendors/new", "Request Vendor"]],
    phase: "commit",
    title: "Request Vendor",
  },
  "/sourcing": {
    activeHref: "/sourcing",
    description: "What is open, what is due, and what needs you.",
    hierarchy: [ORGANIZATION, ["/sourcing", "Sourcing"]],
    phase: "commit",
    title: "Sourcing",
  },
  "/sourcing/rfqs": {
    activeHref: "/sourcing",
    description: "What is open, what is due, and what needs you.",
    hierarchy: [ORGANIZATION, ["/sourcing/rfqs", "RFQs"]],
    phase: "commit",
    title: "RFQs",
  },
  "/sourcing/rfqs/new": {
    activeHref: "/sourcing",
    description: "Choose approved requisition lines and the quantity of each to source.",
    hierarchy: [ORGANIZATION, ["/sourcing/rfqs", "RFQs"], ["/sourcing/rfqs/new", "New RFQ"]],
    phase: "commit",
    title: "New RFQ",
  },
  "/purchase-orders/new": {
    activeHref: "/purchase-orders",
    description: "Order the open quantities of an approved award, one draft per vendor and requisition.",
    hierarchy: [ORGANIZATION, ["/purchase-orders", "Purchase Orders"], ["/purchase-orders/new", "Create Purchase Orders"]],
    phase: "commit",
    title: "Create Purchase Orders",
  },
  "/purchase-orders": {
    activeHref: "/purchase-orders",
    description: "Orders drawn against awards, from draft to issue.",
    hierarchy: [ORGANIZATION, ["/purchase-orders", "Purchase orders"]],
    phase: "commit",
    title: "Purchase orders",
  },
  "/assets": {
    activeHref: "/assets",
    description: "Asset screens are not available yet.",
    hierarchy: [ORGANIZATION, ["/assets", "Assets"]],
    phase: "commit",
    title: "Assets",
  },
  "/search": {
    activeHref: "/search",
    description: "Find records you have access to, by number or name.",
    hierarchy: [ORGANIZATION, ["/search", "Search"]],
    phase: "foundation",
    title: "Search",
  },
  "/notifications": {
    activeHref: "/notifications",
    description: "Approvals, due dates and other updates addressed to you.",
    hierarchy: [ORGANIZATION, ["/notifications", "Notifications"]],
    phase: "foundation",
    title: "Notifications",
  },
  "/bin": {
    activeHref: "/bin",
    description: "Deleted drafts, and the way back.",
    hierarchy: [ORGANIZATION, ["/bin", "Bin"]],
    phase: "foundation",
    title: "Bin",
  },
  "/settings/preferences": {
    activeHref: "/settings/preferences",
    description: "Theme, language, time zone and which updates reach you.",
    hierarchy: [ORGANIZATION, ["/settings/preferences", "Your Preferences"]],
    phase: "foundation",
    title: "Your Preferences",
  },
  "/settings/ai-assistants": {
    activeHref: "/settings/preferences",
    description: "Who may connect an AI assistant, and which ones are connected.",
    hierarchy: [ORGANIZATION, ["/settings/ai-assistants", "AI Assistants"]],
    phase: "foundation",
    title: "AI Assistants",
  },
  "/settings/data-export": {
    activeHref: "/settings/data-export",
    description: "Download all of your organization's data and attachments.",
    hierarchy: [ORGANIZATION, ["/settings/data-export", "Data Export"]],
    phase: "foundation",
    title: "Data Export",
  },
  "/help/keyboard": {
    activeHref: "/projects",
    description: "Press Command K or Control K for the command menu.",
    hierarchy: [ORGANIZATION, ["/help/keyboard", "Keyboard help"]],
    phase: "foundation",
    title: "Keyboard help",
  },
  "/views/archive": {
    activeHref: "/projects",
    description: "Archiving a view is not available yet.",
    hierarchy: [ORGANIZATION, ["/views/archive", "Archive view"]],
    phase: "foundation",
    title: "Archive current view",
  },
  "/_dev/status-gallery": {
    activeHref: "/projects",
    description: "Every closed document status rendered from the shared status vocabulary.",
    hierarchy: [ORGANIZATION, ["/_dev/status-gallery", "Status gallery"]],
    phase: "foundation",
    title: "Status gallery",
  },
  "/_dev/tag-swatches": {
    activeHref: "/projects",
    description: "The fourteen pre-verified tag colours.",
    hierarchy: [ORGANIZATION, ["/_dev/tag-swatches", "Tag swatches"]],
    phase: "foundation",
    title: "Tag swatches",
  },
  "/_dev/grid": {
    activeHref: "/projects",
    description: "The shared server-driven data grid fixture.",
    hierarchy: [ORGANIZATION, ["/_dev/grid", "Data grid"]],
    phase: "plan",
    title: "Data grid",
  },
  "/_dev/forms": {
    activeHref: "/projects",
    description: "The shared accessible form primitives and generated API error bridge.",
    hierarchy: [ORGANIZATION, ["/_dev/forms", "Forms kit"]],
    phase: "foundation",
    title: "Forms kit",
  },
};

// Create and edit screens (TEN-007): a suspended organization shows one panel instead, from this one place.
const WRITE_ROUTE = /\/(new|edit|resubmit|amend|amend\/review)$/;

const INVITE_PATH = pathPattern(INVITE_PATTERN);
const DYNAMIC_PATHS = [WORKFLOW_PATH, PROJECT_PATH, DASHBOARD_PATH, REQUISITION_PATH, REQUISITION_EDIT_PATH, REQUISITION_RESUBMIT_PATH, REQUISITION_AMEND_PATH, REQUISITION_AMEND_REVIEW_PATH, VENDOR_PATH, VENDOR_EDIT_PATH, PO_PATH, PO_ISSUE_PATH, PO_VENDOR_COPY_PATH, PO_CHANGE_PATH, PO_EDIT_PATH, RFQ_PATH, RFQ_COMPARISON_PATH, RFQ_AWARD_PATH, RFQ_EVALUATION_PATH, RFQ_EDIT_PATH, RFQ_AMEND_PATH, REPORTING_UNIT_PATH, REPORTING_PROJECT_PATH, ADMIN_USER_PATH];

function routeFor(path: string): ShellRoute {
  if (WORKFLOW_PATH.test(path)) return { activeHref: "/administration", path, phase: "demand", title: "Approval Workflow", description: "Design and check approval routes.", breadcrumbs: [{ href: "/administration", label: "Administration" }, { href: path, label: "Approval Workflow" }] };
  if (PROJECT_PATH.test(path) || DASHBOARD_PATH.test(path)) return {
    activeHref: "/projects", path, phase: "plan", title: DASHBOARD_PATH.test(path) ? "Project Dashboard" : "Project", description: "Project details and actions.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/projects", label: "Projects" }],
  };
  const report = REPORTING_UNIT_PATH.test(path) ? "Business Unit Report" : REPORTING_PROJECT_PATH.test(path) ? "Project Report" : null;
  if (report) return {
    activeHref: "/reporting", path, phase: "plan", title: report, description: "Key figures, movement over time and what sits below.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/reporting", label: "Reporting" }, { href: path, label: report }],
  };
  const screen = REQUISITION_RESUBMIT_PATH.test(path) ? ["Review Changes Before Resubmitting", "Review Changes"] : REQUISITION_AMEND_PATH.test(path) ? ["Amend Requisition", "Amend"] : REQUISITION_AMEND_REVIEW_PATH.test(path) ? ["Review Amendment", "Review Amendment"] : null;
  if (screen) return {
    activeHref: "/requisitions", path, phase: "demand", title: screen[0]!, description: "Review what changed, what it does to funding, and send it.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/requisitions", label: "Requisitions" }, { href: path, label: screen[1]! }],
  };
  if (REQUISITION_PATH.test(path) || REQUISITION_EDIT_PATH.test(path)) return {
    activeHref: "/requisitions", path, phase: "demand", title: REQUISITION_EDIT_PATH.test(path) ? "Edit Requisition" : "Requisition", description: "Requisition details and actions.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/requisitions", label: "Requisitions" }, { href: path, label: REQUISITION_EDIT_PATH.test(path) ? "Edit" : "Requisition" }],
  };
  if (VENDOR_PATH.test(path)) return {
    activeHref: "/vendors", path, phase: "commit", title: "Vendor", description: "Vendor profile, documents and history.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/vendors", label: "Vendors" }, { href: path, label: "Vendor" }],
  };
  if (VENDOR_EDIT_PATH.test(path)) return {
    activeHref: "/vendors", path, phase: "commit", title: "Request Vendor", description: "Ask for a new vendor to be approved.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/vendors", label: "Vendors" }, { href: path, label: "Request Vendor" }],
  };
  if (PO_EDIT_PATH.test(path)) return {
    activeHref: "/purchase-orders", path, phase: "commit", title: "Edit Purchase Order", description: "Change a draft, then submit it for approval.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/purchase-orders", label: "Purchase Orders" }, { href: path, label: "Edit Purchase Order" }],
  };
  const issued = PO_ISSUE_PATH.exec(path);
  if (issued) return {
    activeHref: "/purchase-orders", path, phase: "commit", title: "Purchase Order Issued", description: "What was sent to the vendor, and whether it arrived.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/purchase-orders", label: "Purchase Orders" }, { href: `/purchase-orders/${issued[1]}`, label: "Purchase Order" }, { href: path, label: "Issued" }],
  };
  if (PO_PATH.test(path)) return {
    activeHref: "/purchase-orders", path, phase: "commit", title: "Purchase Order", description: "Where this order is, what it holds and who has it.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/purchase-orders", label: "Purchase Orders" }, { href: path, label: "Purchase Order" }],
  };
  if (PO_VENDOR_COPY_PATH.test(path)) return {
    activeHref: "/purchase-orders", path, phase: "commit", title: "Vendor Copy", description: "What the supplier receives: one email and one PDF.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/purchase-orders", label: "Purchase Orders" }, { href: path.replace(/\/vendor-copy$/, ""), label: "Purchase Order" }, { href: path, label: "Vendor Copy" }],
  };
  const change = PO_CHANGE_PATH.exec(path);
  if (change) return {
    activeHref: "/purchase-orders", path, phase: "commit", title: "Change Order", description: "What changes in the next version, and what it does to the budget.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/purchase-orders", label: "Purchase Orders" }, { href: `/purchase-orders/${change[1]}`, label: "Purchase Order" }, { href: path, label: "Change Order" }],
  };
  if (RFQ_PATH.test(path)) return {
    activeHref: "/sourcing", path, phase: "commit", title: "RFQ", description: "Where this RFQ is, and who has what.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/sourcing/rfqs", label: "RFQs" }, { href: path, label: "RFQ" }],
  };
  if (RFQ_COMPARISON_PATH.test(path)) return {
    activeHref: "/sourcing", path, phase: "commit", title: "Bid Comparison", description: "Bids side by side, once the bidding stop time has passed.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/sourcing/rfqs", label: "RFQs" }, { href: path.replace(/\/comparison$/, ""), label: "RFQ" }, { href: path, label: "Bid Comparison" }],
  };
  if (RFQ_AWARD_PATH.test(path)) return {
    activeHref: "/sourcing", path, phase: "commit", title: "Award", description: "A draft that must pass three checks before it goes for approval.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/sourcing/rfqs", label: "RFQs" }, { href: path.replace(/\/award$/, ""), label: "RFQ" }, { href: path, label: "Award" }],
  };
  if (RFQ_EVALUATION_PATH.test(path)) return {
    activeHref: "/sourcing", path, phase: "commit", title: "Evaluation", description: "Declare any conflict first, then score each vendor.",
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/sourcing/rfqs", label: "RFQs" }, { href: path.replace(/\/evaluation$/, ""), label: "RFQ" }, { href: path, label: "Evaluation" }],
  };
  if (RFQ_EDIT_PATH.test(path) || RFQ_AMEND_PATH.test(path)) {
    const editing = RFQ_EDIT_PATH.test(path), detail = path.replace(/\/(edit|amend)$/, "");
    return {
      activeHref: "/sourcing", path, phase: "commit", title: editing ? "Edit RFQ" : "Amend RFQ", description: editing ? "What exactly am I asking for, and from whom?" : "What changed, why, and who will be told?",
      breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: "/sourcing/rfqs", label: "RFQs" }, { href: detail, label: "RFQ" }, { href: path, label: editing ? "Edit" : "Amend" }],
    };
  }
  if (ADMIN_USER_PATH.test(path)) {
    return {
      activeHref: "/administration",
      breadcrumbs: [
        { href: ORGANIZATION[0], label: ORGANIZATION[1] },
        { href: "/administration", label: "Administration" },
        { href: path, label: "Effective access" },
      ],
      description: "Inspect active and pending grants and the source of every permission.",
      path,
      phase: "foundation",
      title: "Effective access",
    };
  }
  const definition = ROUTES[path as RoutePath] ?? ROUTES["/"];
  return {
    ...definition,
    breadcrumbs: definition.hierarchy.map(([href, label]) => ({ href, label })),
    path,
  };
}

// Shell routes with no screen of their own.
const UNBUILT_PATHS: readonly string[] = ["/organization", "/administration", "/assets", "/help/keyboard", "/views/archive"];

// SUP-004: a module that can be switched off for an organization.
const GATED_PATH = /^\/assets(\/|$)/;
// Navigation offers a module that can be switched off only once /me confirms it is on.
const UNCONFIRMED_FEATURES: readonly string[] = ["assets"];
const isKnown = (path: string) => path in ROUTES || SIGNUP_PATHS.includes(path) || DYNAMIC_PATHS.some(pattern => pattern.test(path));

function activateRoute(path: string): ShellRoute {
  const route = routeFor(path);
  // An unknown address falls back to the Home shell; only its title says otherwise (2.4.2).
  // An address that may not exist for this person is named once that is known.
  setPageTitle(GATED_PATH.test(path) || path === "/operator/graduation" ? NEUTRAL_TITLE : path === CONNECT_PATH ? "Connect an AI Assistant" : isKnown(path) ? route.title : NOT_FOUND_TITLE);
  return route;
}

// A record that answers after the person has left must not name the page they went to.
const onScreen = (id: string) => window.location.pathname.split("/").includes(id);

export default function RootRoute() {
  const [projectHeading, setProjectHeading] = useState<{ id: string; title: string; unit: string; number: string; buId: string } | null>(null);
  const onProjectLoaded = useCallback((project: Project, unit: string) => {
    if (!onScreen(project.id)) return;
    setPageTitle(project.name);
    setProjectHeading({ id: project.id, title: project.name, unit, number: project.number, buId: project.bu_id });
  }, []);
  const [requisitionHeading, setRequisitionHeading] = useState<{ id: string; title: string } | null>(null);
  const onRequisitionLoaded = useCallback((id: string, title: string) => { if (onScreen(id)) { setPageTitle(title); setRequisitionHeading({ id, title }); } }, []);
  const [visit, setVisit] = useState(0);
  const verified = useRef(false);
  const [allowed, setAllowed] = useState(false);
  const [approvedRoute, setApprovedRoute] = useState<ShellRoute | null>(null);
  const [tenantName, setTenantName] = useState<string | null>(null);
  const [disabledFeatures, setDisabledFeatures] = useState<Features>("loading");
  const [failed, setFailed] = useState(false);
  const readOnly = useReadOnly();
  const [route, setRoute] = useState(() => { installHistoryIndex(); return activateRoute(window.location.pathname); });

  useEffect(() => {
    const onPopState = (event: PopStateEvent) => {
      // UX-003: Back/Forward asks like in-app navigation; cancelling steps back with history.go().
      if (consumeRestoring() || !settlePop(event.state)) return;
      setAllowed(false); setFailed(false); setRoute(activateRoute(window.location.pathname)); };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  const navigate = useCallback((href: string) => {
    if (!confirmLeave()) return; // UX-003: dirty forms ask before in-app navigation
    setAllowed(false);
    if (AUTH_PATHS.includes(new URL(href, window.location.origin).pathname)) { verified.current = false; setApprovedRoute(null); }
    setFailed(false);
    // The bare address of the page on screen drops its query, so the page starts over with it.
    if (window.location.search && window.location.pathname === href) setVisit(n => n + 1);
    if (new URL(href, window.location.href).href !== window.location.href) window.history.pushState(null, "", href);
    setRoute(activateRoute(new URL(href, window.location.origin).pathname));
  }, []);
  // A module switched off for this tenant looks like a page that never existed, title included.
  useEffect(() => {
    if (GATED_PATH.test(route.path) && typeof disabledFeatures !== "string") setPageTitle(disabledFeatures.includes("assets") ? NOT_FOUND_TITLE : route.title);
  }, [disabledFeatures, route]);
  useEffect(() => {
    if (route.path === STATUS_PATH || LEGAL_PATHS.includes(route.path) || RESET_PATHS.includes(route.path) || SIGNUP_PATHS.includes(route.path) || route.path === "/invite" || INVITE_PATH.test(route.path)) return;
    let active = true;
    void probe().then(access => {
      if (!active) return;
      const auth = AUTH_PATHS.includes(route.path);
      if (access === 'error') { setFailed(true); return; }
      if (!auth) {
        if (access === 'verified') { verified.current = true; setApprovedRoute(route); setAllowed(true);
          void apiClient.GET('/api/v1/auth/organizations').then(({ data }) => {
            if (!active || !data) return;
            const current = data.items.find(item => item.org_id === data.current_org_id);
            if (current) setTenantName(organizationName(current));
          });
        }
        else navigate(`${destination(access, '/')}?return=${encodeURIComponent(safeReturn(window.location.pathname + window.location.search + window.location.hash))}`);
      } else if (route.path !== '/sign-in' && access === 'signin') {
        navigate(`/sign-in?return=${encodeURIComponent(safeReturn(new URLSearchParams(window.location.search).get('return')))}`);
      } else if (route.path === '/sign-in' && access !== 'signin') {
        const back = safeReturn(new URLSearchParams(window.location.search).get('return'));
        navigate(destination(access, back) + (access === 'verified' ? '' : `?return=${encodeURIComponent(back)}`));
      }
    });
    return () => { active = false; };
  }, [route, navigate]);
  useEffect(() => {
    const ended = (response: Response) => {
      // A 401 that carries Retry-After is a limit, not an ended session (E30-S10 P14).
      if (verified.current && response.status === 401 && !response.headers.has("Retry-After") && !AUTH_PATHS.includes(window.location.pathname)) {
        navigate(`/sign-in?ended=1&return=${encodeURIComponent(safeReturn(window.location.pathname + window.location.search + window.location.hash))}`);
      }
    };
    const middleware = { onResponse({ request, response }: { request: Request; response: Response }) { ended(response); recordResponse(response); noticeRefusedWrite(request.method, new URL(request.url), response); }, onError({ error }: { error: unknown }) { recordNoAnswer(error); } };
    apiClient.use(middleware);
    // Existing features use native fetch as well as the generated client. Observe
    // same-origin API responses from both without changing their request contracts.
    const original = window.fetch;
    const observed: typeof window.fetch = async (...args) => {
      const input = args[0];
      const url = new URL(input instanceof Request ? input.url : String(input), window.location.href);
      const api = url.origin === window.location.origin && url.pathname.startsWith('/api/');
      const response = await original(...args).catch((error: unknown) => { if (api) recordNoAnswer(error); throw error; });
      if (api) { ended(response); recordResponse(response); noticeRefusedWrite((input instanceof Request ? input.method : args[1]?.method ?? "GET").toUpperCase(), url, response); }
      return response;
    };
    window.fetch = observed;
    return () => {
      apiClient.eject(middleware);
      if (window.fetch === observed) window.fetch = original;
    };
  }, [navigate]);
  if (route.path === STATUS_PATH) return <StatusPage />;
  if (LEGAL_PATHS.includes(route.path)) return <LegalPage path={route.path as "/terms" | "/privacy" | "/subprocessors"} />;
  if (route.path === "/invite" || INVITE_PATH.test(route.path)) return <InviteScreen navigate={navigate} />;
  if (RESET_PATHS.includes(route.path)) return <Reset key={route.path} path={route.path} navigate={navigate} />;
  if (SIGNUP_PATHS.includes(route.path)) return <SignUp key={route.path} path={route.path} navigate={navigate} />;
  if (AUTH_PATHS.includes(route.path)) return <Screens key={route.path} path={route.path} navigate={navigate} probeFailed={failed} />;
  if (failed) return <main><h1>We could not reach the server</h1><p>Your page is kept. Check your connection and try again.</p><ErrorReference /><button onClick={() => window.location.reload()}>Try again</button></main>;
  if (!allowed && !approvedRoute) return <main role="status">Checking your session</main>;
  // Reached from the assistant, not from a menu: signed in first, then the authentication layout.
  if (route.path === CONNECT_PATH) return allowed ? <ConnectAssistant navigate={navigate} /> : <main role="status">Checking your session</main>;
  // Keep the last authorized shell mounted during the probe; no new route is rendered early.
  const shellRoute = allowed ? route : approvedRoute!;
  if (shellRoute.path === "/operator/graduation") return <GraduationPage navigate={navigate} notFound={<NotFound navigate={navigate} standalone />} />;
  const workflowId = shellRoute.path.match(WORKFLOW_PATH)?.[1];
  const projectId = shellRoute.path.match(PROJECT_PATH)?.[1];
  const dashboardId = shellRoute.path.match(DASHBOARD_PATH)?.[1];
  const loadedHeading = projectHeading?.id === (projectId ?? dashboardId) ? projectHeading : null;
  const displayedRoute = loadedHeading ? { ...shellRoute, title: loadedHeading.title,
    breadcrumbs: [{ href: "/organization", label: "Organization" }, { href: `/budget?unit_id=${loadedHeading.buId}`, label: loadedHeading.unit }, { href: shellRoute.path, label: `${loadedHeading.number} ${loadedHeading.title}` }] } : shellRoute;
  const requisitionId = shellRoute.path.match(REQUISITION_PATH)?.[1];
  const requisitionEditId = shellRoute.path.match(REQUISITION_EDIT_PATH)?.[1];
  const resubmitId = shellRoute.path.match(REQUISITION_RESUBMIT_PATH)?.[1];
  const amendId = shellRoute.path.match(REQUISITION_AMEND_PATH)?.[1];
  const amendReviewId = shellRoute.path.match(REQUISITION_AMEND_REVIEW_PATH)?.[1];
  const titledRoute = requisitionHeading && requisitionHeading.id === (requisitionId ?? requisitionEditId) ? { ...displayedRoute, title: requisitionHeading.title, breadcrumbs: displayedRoute.breadcrumbs.map((item, i, all) => i === all.length - 1 ? { ...item, label: requisitionHeading.title } : item) } : displayedRoute;
  const reportingUnitId = shellRoute.path.match(REPORTING_UNIT_PATH)?.[1];
  const reportingProjectId = shellRoute.path.match(REPORTING_PROJECT_PATH)?.[1];
  const adminUserId = shellRoute.path.match(ADMIN_USER_PATH)?.[1];
  const vendorId = shellRoute.path.match(VENDOR_PATH)?.[1];
  const vendorEditId = shellRoute.path.match(VENDOR_EDIT_PATH)?.[1];
  const poId = shellRoute.path.match(PO_PATH)?.[1];
  const poIssuedId = shellRoute.path.match(PO_ISSUE_PATH)?.[1];
  const poVendorCopyId = shellRoute.path.match(PO_VENDOR_COPY_PATH)?.[1];
  const poChange = shellRoute.path.match(PO_CHANGE_PATH);
  const poEditId = shellRoute.path.match(PO_EDIT_PATH)?.[1];
  const rfqId = shellRoute.path.match(RFQ_PATH)?.[1];
  const comparisonRfqId = shellRoute.path.match(RFQ_COMPARISON_PATH)?.[1];
  const awardRfqId = shellRoute.path.match(RFQ_AWARD_PATH)?.[1];
  const editRfqId = shellRoute.path.match(RFQ_EDIT_PATH)?.[1];
  const evaluationRfqId = shellRoute.path.match(RFQ_EVALUATION_PATH)?.[1];
  const amendRfqId = shellRoute.path.match(RFQ_AMEND_PATH)?.[1];

  // While a probe is in flight the shell still shows the last approved route, not `route`.
  const gated = GATED_PATH.test(shellRoute.path);
  const unsettled = gated && typeof disabledFeatures === "string" ? disabledFeatures : null;
  const shellHidden = gated && unsettled === null && disabledFeatures.includes("assets");
  const notFound = shellHidden || !isKnown(shellRoute.path);
  const shownRoute = unsettled ? { ...routeFor("/organization"), description: "", path: shellRoute.path, title: unsettled === "failed" ? "Page Not Loaded" : "Loading" } : notFound ? { ...routeFor("/"), path: shellRoute.path, title: "Page Not Found", description: "", breadcrumbs: [{ href: "/", label: "Home" }] } : titledRoute;
  return (
    <LeavingPage value={shellRoute.path !== route.path}>
    <AppShell disabledFeatures={typeof disabledFeatures === "string" ? UNCONFIRMED_FEATURES : disabledFeatures} onDisabledFeatures={setDisabledFeatures} navigate={navigate} route={{ ...shownRoute, breadcrumbs: shownRoute.breadcrumbs.map(item => ({ ...item, label: item.href === "/organization" && tenantName ? tenantName : item.label })) }}>
      {readOnly && WRITE_ROUTE.test(shellRoute.path) ? <ReadOnlyOrganization navigate={navigate} /> : <Fragment key={visit}>
      {unsettled === "failed" ? <div role="alert"><p>This page could not be loaded. Nothing was changed. Try again.</p><button onClick={() => window.location.reload()} type="button">Try Again</button><ErrorReference /></div> : undefined}
      {notFound ? <NotFound navigate={navigate} /> : undefined}
      {!notFound && !unsettled && UNBUILT_PATHS.includes(shellRoute.path) ? <Unbuilt path={shellRoute.path} description={shownRoute.description} navigate={navigate} /> : undefined}
      {shellRoute.path === "/projects" ? <ProjectList navigate={navigate} /> : undefined}
      {shellRoute.path === "/notifications" ? <NotificationsPage navigate={navigate} /> : undefined}
      {shellRoute.path === "/bin" ? <Bin navigate={navigate} /> : undefined}
      {shellRoute.path === "/settings/preferences" ? <><PreferencesPage /><AssistantsCard navigate={navigate} /></> : undefined}
      {shellRoute.path === "/settings/ai-assistants" ? <AiAssistants /> : undefined}
      {shellRoute.path === "/settings/data-export" ? <DataExport /> : undefined}
      {shellRoute.path === "/search" ? <SearchPage navigate={navigate} visit={shellRoute} /> : undefined}
      {shellRoute.path === "/vendors" ? <VendorList key={window.location.search} navigate={navigate} /> : undefined}
      {shellRoute.path === "/vendors/new" ? <NewVendor navigate={navigate} /> : undefined}
      {vendorEditId ? <EditVendor key={vendorEditId} id={vendorEditId} navigate={navigate} /> : undefined}
      {shellRoute.path === "/sourcing" || shellRoute.path === "/sourcing/rfqs" ? <RfqList key={window.location.search} navigate={navigate} /> : undefined}
      {shellRoute.path === "/purchase-orders" ? <PurchaseOrderList key={window.location.search} navigate={navigate} /> : undefined}
      {shellRoute.path === "/purchase-orders/new" ? <NewPurchaseOrders key={window.location.search} navigate={navigate} /> : undefined}
      {poId ? <PurchaseOrderDetail key={poId} id={poId} navigate={navigate} /> : undefined}
      {poIssuedId ? <PurchaseOrderIssued key={poIssuedId} id={poIssuedId} navigate={navigate} /> : undefined}
      {poVendorCopyId ? <PurchaseOrderVendorCopy key={poVendorCopyId} id={poVendorCopyId} navigate={navigate} /> : undefined}
      {poChange ? <PurchaseOrderChange key={poChange[0]} id={poChange[1]!} number={Number(poChange[2])} navigate={navigate} /> : undefined}
      {poEditId ? <EditPurchaseOrder key={poEditId} id={poEditId} navigate={navigate} /> : undefined}
      {rfqId ? <RfqDetail key={rfqId} id={rfqId} navigate={navigate} /> : undefined}
      {editRfqId ? <EditRfq key={editRfqId} id={editRfqId} navigate={navigate} /> : undefined}
      {amendRfqId ? <AmendRfq key={amendRfqId} id={amendRfqId} navigate={navigate} /> : undefined}
      {awardRfqId ? <RfqAward key={awardRfqId} id={awardRfqId} navigate={navigate} /> : undefined}
      {evaluationRfqId ? <RfqEvaluation key={evaluationRfqId} id={evaluationRfqId} navigate={navigate} /> : undefined}
      {comparisonRfqId ? <RfqComparison key={comparisonRfqId} id={comparisonRfqId} navigate={navigate} /> : undefined}
      {vendorId ? <VendorDetail key={vendorId} id={vendorId} navigate={navigate} /> : undefined}
      {shellRoute.path === "/requisitions" ? <RequisitionList key={window.location.search} navigate={navigate} /> : undefined}
      {shellRoute.path === "/requisitions/new" ? <NewRequisition navigate={navigate} /> : undefined}
      {shellRoute.path === "/sourcing/rfqs/new" ? <NewRfq key={window.location.search} navigate={navigate} /> : undefined}
      {requisitionId ? <RequisitionDetail key={requisitionId} id={requisitionId} navigate={navigate} onLoaded={onRequisitionLoaded} /> : undefined}
      {requisitionEditId ? <EditRequisition key={requisitionEditId} id={requisitionEditId} navigate={navigate} onLoaded={onRequisitionLoaded} /> : undefined}
      {resubmitId ? <ResubmitRequisition key={resubmitId} id={resubmitId} navigate={navigate} /> : undefined}
      {amendId ? <AmendRequisition key={amendId} id={amendId} navigate={navigate} /> : undefined}
      {amendReviewId ? <AmendReview key={amendReviewId} id={amendReviewId} navigate={navigate} /> : undefined}
      {shellRoute.path === "/projects/new" ? <NewProject navigate={navigate} /> : undefined}
      {dashboardId ? <Dashboard key={`${dashboardId}-${window.location.search}`} id={dashboardId} navigate={navigate} onLoaded={onProjectLoaded} /> : undefined}
      {shellRoute.path === "/approvals" ? <ApprovalInbox navigate={navigate} /> : undefined}
      {shellRoute.path === "/approvals/availability" ? <ApprovalAvailability navigate={navigate} /> : undefined}
      {shellRoute.path === "/budget" ? <BudgetOverview key={window.location.search} navigate={navigate} /> : undefined}
      {shellRoute.path === "/reporting" ? <ReportingDashboard key="reporting" target={{ kind: "organization" }} navigate={navigate} /> : undefined}
      {shellRoute.path === "/" ? <Home navigate={navigate} /> : undefined}
      {shellRoute.path === "/reporting/mine" ? <ReportingDashboard key="reporting-mine" target={{ kind: "mine" }} navigate={navigate} /> : undefined}
      {shellRoute.path === "/reporting/exports" ? <ReportExports /> : undefined}
      {reportingUnitId ? <ReportingDashboard key={reportingUnitId} target={{ kind: "unit", id: reportingUnitId }} navigate={navigate} /> : undefined}
      {reportingProjectId ? <ReportingDashboard key={reportingProjectId} target={{ kind: "project", id: reportingProjectId }} navigate={navigate} /> : undefined}
      {shellRoute.path === "/admin/approval-workflows" ? <WorkflowList navigate={navigate} /> : undefined}
      {shellRoute.path === "/admin/vendor-questionnaires" ? <VendorQuestionnaires /> : undefined}
 {shellRoute.path === "/admin/sending-domain" ? <SendingDomain /> : undefined}
      {workflowId ? <WorkflowBuilder key={workflowId} id={workflowId} navigate={navigate} /> : undefined}
      {projectId ? <ProjectDetail key={projectId} id={projectId} navigate={navigate} onLoaded={onProjectLoaded} /> : undefined}
      {shellRoute.path === "/_dev/status-gallery" ? <StatusGallery /> : undefined}
      {shellRoute.path === "/_dev/tag-swatches" ? <TagSwatchGallery /> : undefined}
      {shellRoute.path === "/_dev/grid" ? <GridGallery /> : undefined}
      {shellRoute.path === "/_dev/forms" ? <FormGallery /> : undefined}
      {adminUserId === undefined ? undefined : <EffectiveAccessExplorer userId={adminUserId} />}
      </Fragment>}
    </AppShell>
    </LeavingPage>
  );
}
