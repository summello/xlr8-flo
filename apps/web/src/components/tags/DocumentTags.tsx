import { useState } from "react";
import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import { AccessEnded, useLoad } from "../requisitions/useLoad";
import type { TagDocumentType } from "./types";

/** One request for both the strip and the card. A failed refetch keeps what was loaded. */
export function useDocumentTags(documentType: TagDocumentType, documentId: string | null | undefined, refresh: unknown = 0) {
  const [refusal, setRefusal] = useState<{ status?: number; reference?: string | null }>({});
  const load = useLoad(async () => {
    if (!documentId) return null;
    const { data, error, response } = await apiClient.GET("/api/v1/documents/{document_type}/{document_id}/tags/options", { params: { path: { document_type: documentType, document_id: documentId } } });
    if (!data) {
      setRefusal({ status: response?.status, reference: (error as components["schemas"]["ProblemDetails"] | undefined)?.correlation_id });
      throw new (response?.status === 403 ? AccessEnded : Error)("Tags could not be loaded.");
    }
    return data;
  }, [documentType, documentId, refresh]);
  return { ...load, ...refusal, documentType, documentId };
}

export type DocumentTagsState = ReturnType<typeof useDocumentTags>;
