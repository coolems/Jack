/**
 * preview/preview-wrap.js - Word Wrap toggle (default ON) + localStorage persistence
 *
 * View mode only. Wrap ON:  long lines wrap below instead of scrolling out of view;
 * the gutter switches from a separate number column to a CSS counter rendered inside
 * each line's <div> (see 02-tree-preview-editor.css), so number N always sits on the
 * first visual row of line N and can never drift.
 * Wrap OFF: the original two-column layout (sticky .line-numbers gutter + white-space:
 * pre text pane, horizontal scroll) is used again - 1 line == 1 row == 1 number.
 */

import { PreviewManager } from './preview-class.js';

Object.assign(PreviewManager.prototype, {
    /**
     * Wire the Word Wrap button in the preview panel header.
     */
    setupWrapToggle() {
        const btn = document.getElementById('previewWrapBtn');
        if (!btn) return;

        this._paintWrapBtn(btn);
        btn.onclick = () => {
            this.wrapLines = !this.wrapLines;
            localStorage.setItem('coolems_preview_wrap', this.wrapLines ? '1' : '0');
            this._paintWrapBtn(btn);

            // Re-render the current file with the new mode (view mode only - edit
            // mode owns the textarea and is never touched here). Keep the scroll
            // position like reapplyHighlighting does.
            if (this.currentContent !== null && this.currentFile && !this.isDiffMode && !this.isEditing) {
                const scrollTop = this.previewContent ? this.previewContent.scrollTop : 0;
                void this.renderPreview(this.currentContent, this.currentFile.name)
                    .then(() => { if (this.previewContent) this.previewContent.scrollTop = scrollTop; })
                    .catch(e => console.error('[Preview] wrap toggle render failed:', e));
            }
        };
    },

    /**
     * Restore the saved wrap state (default: ON).
     */
    restoreWrap() {
        const saved = localStorage.getItem('coolems_preview_wrap');
        this.wrapLines = saved === null ? true : saved === '1';
    },

    _paintWrapBtn(btn) {
        btn.classList.toggle('active', !!this.wrapLines);
        btn.setAttribute('aria-pressed', this.wrapLines ? 'true' : 'false');
        btn.title = this.wrapLines ? 'Word Wrap: On' : 'Word Wrap: Off';
    }
});
