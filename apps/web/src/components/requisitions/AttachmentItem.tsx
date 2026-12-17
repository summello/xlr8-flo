import { formatNumber } from "../../lib/format";
import Person from "../ui/Person";
import type { Attachment } from "./api";
import { SCAN } from "./scan";

/** One file row. A download link exists only where the status says the file may be opened. */
export default function AttachmentItem({ file }: { file: Attachment }) {
  const scan = SCAN[file.scan_status]; const Icon = scan.Icon;
  return <li>
    <div>{scan.why === null ? <a href={`/api/v1/attachments/${file.id}/content`}>{file.display_name}</a> : <span>{file.display_name}</span>}
      <span>{file.media_type.split("/").pop()?.toUpperCase()} · {formatNumber(Math.max(1, file.size_bytes / 1024), { maximumFractionDigits: 0 })} KB · <Person name={file.uploaded_by_name} email={file.uploaded_by_email} /></span>
      {scan.why && <span>{scan.why}</span>}</div>
    <span className="req-pill" data-tone={scan.tone}><Icon aria-hidden="true" weight="regular" />{scan.word}</span></li>;
}
