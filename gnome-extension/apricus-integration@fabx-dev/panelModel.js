// SPDX-License-Identifier: GPL-3.0-or-later
// Pure presentation model; decisions about playback remain server-owned.
export function menuModel(status, pending = false) {
    if (!status)
        return {action: 'resume', method: null, stop: false, state: 'unavailable', reasons: []};
    const manual = status.manual_pause || status.manual_stop;
    const auto = status.reasons.filter(reason =>
        ['fullscreen', 'maximized', 'screen_locked', 'extension_lost'].includes(reason));
    const pause = !manual && status.desired === 'playing' && status.state === 'playing';
    const actionable = status.has_source && !pending &&
        (manual || (pause && auto.length === 0));
    return {
        action: pause ? 'pause' : 'resume',
        method: actionable ? (status.manual_stop ? 'resume_playback' :
            manual ? 'start_playback' : 'pause_playback') : null,
        stop: status.has_source && !status.manual_stop && !pending,
        state: status.error ? 'error' : status.state,
        reasons: auto,
        transitioning: status.has_source && !status.error &&
            status.state !== 'unavailable' && status.state !== status.desired,
    };
}
