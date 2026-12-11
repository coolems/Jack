/**
 * preview/preview-manager.js - entry point (singleton + bootstrap)
 *
 * Split from static/ui/preview.js (2026-09-18). Phase 1: verbatim method cut - no behavior change.
 * Entry point of the preview module group, loaded as <script type="module"> in index.html.
 */

import { PreviewManager } from './preview-class.js';

// Feature modules extend PreviewManager.prototype on import (order-independent).
import './preview-fontsize.js';
import './preview-schema.js';
import './preview-wrap.js?v=20261210a';
import './preview-load.js?v=20261212c';
import './preview-render.js?v=20261212a';
import './preview-image-meta.js?v=20261116a';  // ADDED (2026-09-18): EXIF/GPS/size card under images
import './preview-image-tools.js?v=20261213a';   // ADDED (2026-12-12): image editor model + toolbar
import './preview-image-interact.js?v=20261213a'; // ADDED (2026-12-12): wheel zoom / mouse3 pan / crop / copy / pencil
import './preview-edit-mode.js?v=20261005b';
import './preview-compare.js';
import './preview-diff-buttons.js?v=20261005b';
import './preview-actions.js?v=20261212a';
import './preview-utils.js?v=20261116a';

// Create singleton instance (kept as window global - consumers: app.js, index.html init IIFE,
// diff/diff_ui.js, files/preview-core.js all check `window.PreviewManager`)
const previewManagerInstance = new PreviewManager();
if (typeof window !== 'undefined') {
    window.PreviewManager = previewManagerInstance;
}

// Auto-initialize on DOMContentLoaded (module scripts run deferred: after classic scripts,
// before the event fires - same effective timing as the original classic script).
document.addEventListener('DOMContentLoaded', () => {
    if (window.PreviewManager && typeof window.PreviewManager.init === 'function') {
        window.PreviewManager.init();
        console.log('[PreviewManager] Auto-initialized on DOMContentLoaded');
    }
});

export default previewManagerInstance;
