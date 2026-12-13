import { useEffect } from 'react';
import { track } from '../analytics/track';
import { EVENTS } from '../analytics/events';

export function ClaimForm({ policy }) {
  useEffect(() => {
    track(EVENTS.CLAIM_FORM_STARTED, { claim_identifier: policy.draftClaimId });
  }, []);

  async function uploadEvidence(file) {
    if (file.size > MAX_UPLOAD_BYTES) {
      track(EVENTS.DOCUMENT_UPLOAD_FAILED, { reason: 'file_too_large' });
      return;
    }
    await upload(file);
  }

  async function onSubmitClaim(values) {
    await createClaim(values);
    track(EVENTS.CLAIM_SUBMITTED, { has_documents: values.files.length > 0 });
  }

  return <form onSubmit={onSubmitClaim}><input type="file" onChange={(e) => uploadEvidence(e.target.files[0])} /></form>;
}
