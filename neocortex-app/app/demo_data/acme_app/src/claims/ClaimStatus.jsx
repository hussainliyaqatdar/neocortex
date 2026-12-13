import { useEffect } from 'react';
import { track } from '../analytics/track';
import { EVENTS } from '../analytics/events';

// Where a policyholder checks how far their claim has got.
export function ClaimStatusPage({ claimId }) {
  useEffect(() => {
    track(EVENTS.CLAIM_STATUS_VIEWED, { claim_identifier: claimId });
  }, [claimId]);
  return <StatusTimeline claimId={claimId} />;
}
