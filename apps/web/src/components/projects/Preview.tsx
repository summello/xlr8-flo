import * as Dialog from "@radix-ui/react-dialog";
import { X } from "@phosphor-icons/react";
import StatusPill from "../status/StatusPill";
import Money from "../ui/Money";
import Person from "../ui/Person";
import { label, type Project, type ProjectStatus } from "./api";
import KeyValue from "../help/KeyValue";

export default function ProjectPreview({ project, close, open, origin }: {
  project: Project | null; close: () => void; open: (id: string) => void; origin: HTMLElement | null;
}) {
  return <Dialog.Root open={project !== null} onOpenChange={isOpen => { if (!isOpen) close(); }}>
    <Dialog.Portal><Dialog.Overlay className="grid-sheet-overlay glass-sheet-backdrop" />
      <Dialog.Content className="grid-record-sheet material-surface material-shadow" data-shadow="lg" onCloseAutoFocus={e => { e.preventDefault(); origin?.focus(); }}>
        <Dialog.Title>{project?.name}</Dialog.Title>
        <Dialog.Description>Project summary. Open the project to work with its full details.</Dialog.Description>
        {project && <><dl className="project-facts">
          <KeyValue label="Number" help={null}>{project.number}</KeyValue>
          <KeyValue label="Status" help="status"><StatusPill docType="project" status={project.status as ProjectStatus} /></KeyValue>
          <KeyValue label="Business unit" help="business_unit">{project.bu_name ?? "Not available"}</KeyValue>
          <KeyValue label="Owner" help="owner">{project.owner_email ? <Person name={project.owner_name} email={project.owner_email} /> : "Not available"}</KeyValue>
          <KeyValue label="Health" help="health">{label(project.health)}</KeyValue>
          <KeyValue label="Available" help="available"><Money value={project.available ?? null} currency={project.currency} /></KeyValue>
        </dl><button onClick={() => open(project.id)}>Open project</button></>}
        <Dialog.Close aria-label="Close project preview" className="grid-sheet-close"><X aria-hidden="true" weight="regular" /></Dialog.Close>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
