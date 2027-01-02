import React from 'react';

// Top-right chip on the camera card while someone else overlaps the user
// (pose.js info.occluded): scoring is paused until they move away. Same shape
// as CameraStage's tracking chip; amber dot = attention, the words say what
// is going on (colour is never the only signal). Passed as CameraStage's
// `topRight`, so it replaces the tracking chip while it shows.
export default function OccludedChip() {
  return (
    <p
      data-occluded-chip=""
      className="inline-flex shrink-0 items-center gap-2 rounded-full px-3 py-1.5 @xl:px-4 @xl:py-2 text-xs @xl:text-sm font-semibold shadow-lg transition-colors duration-300 bg-warn-soft text-ink"
    >
      <span aria-hidden="true" className="h-2 w-2 @xl:h-2.5 @xl:w-2.5 shrink-0 rounded-full bg-warn" />
      <span className="hidden @md:inline">Someone{'\u2019'}s in front of you {'\u00b7'} paused</span>
      <span className="@md:hidden">Paused</span>
    </p>
  );
}
