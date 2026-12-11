/**
 * preview/preview-render.js - renderPreview branches (pdf/image/highlighted/plain) + panel UI
 *
 * Split from static/ui/preview.js (2026-09-18). Phase 1: verbatim method cut - no behavior change.
 * Entry point of the group: preview-manager.js (loaded as <script type="module"> in index.html).
 */
import { PreviewManager } from './preview-class.js';
import { buildAuthedUrl } from './preview-utils.js?v=20261116a';

Object.assign(PreviewManager.prototype, {
    // SECURITY fix 2026-10-05: ASYNC on purpose - the image/PDF branches must await
    // buildAuthedUrl() (it mints a short-lived media token). Every caller already awaits.
    async renderPreview(content, filename) {
        if (!this.previewContent) return;

        const schema = window.SchemaManager ? window.SchemaManager.getCurrentSchema() : null;

        let html = '';

        // Check if this is an image file or PDF. (2026-12-11) this.isImage is the
        // backend magic-bytes sniff result - true even for wrong/missing extensions.
        const imageExtensions = ['png', 'jpg', 'jpeg', 'jpe', 'jfif', 'gif', 'webp', 'bmp', 'dib', 'tif', 'tiff', 'ico', 'icns', 'svg', 'svgz', 'avif', 'apng', 'tga', 'ras', 'pcx', 'hdr', 'qoi'];
        const ext = filename.split('.').pop().toLowerCase();
        const isImage = imageExtensions.includes(ext) || this.isImage;
        const isPdf = this.pdfExtensions.includes(ext);

        // (2026-12-10) Word Wrap (this.wrapLines, default ON - preview-wrap.js).
        // ON:  every text branch wraps long lines below; the gutter numbers move INSIDE
        //      each line's <div> as a CSS counter pinned at the panel's left frame (see
        //      02-tree-preview-editor.css), so a wrapped line keeps its number on the
        //      first visual row and the mapping number N <-> line N can never break.
        //      The counter gutter width is dynamic: --ln-digits = digits of the line
        //      count (99 lines -> 2, 1000 -> 3), plus one blank digit of right padding.
        // OFF: the classic layout - sticky .line-numbers column + white-space: pre pane
        //      with horizontal scroll (1 line == 1 row == 1 number).
        const wrap = !!this.wrapLines;

        if (isPdf) {
            // Render PDF as iframe - use the download endpoint with inline=true.
            // SECURITY fix 2026-10-05: ?t=<media token> instead of ?api_key=... (the master
            // key no longer appears in any URL; see preview-utils.js buildAuthedUrl()).
            const pdfUrl = await buildAuthedUrl(`/api/download?path=${encodeURIComponent(this.currentFile.path)}&inline=true`);
            html = `
                <div style="width:100%; height:100%; min-height: 600px;">
                    <iframe src="${this.escapeAttr(pdfUrl)}" 
                            style="width:100%; height:700px; border:none; border-radius:8px;" 
                            title="${this.escapeAttr(filename)}"></iframe>
                </div>
            `;
        } else if (isImage) {
            // SECURITY (2026-08-25): /files/ is no longer public - serve images through
            // the authenticated download endpoint. The canvas image load can't send
            // headers, so since 2026-10-05 it carries a short-lived media token (?t=)
            // minted via header auth - never the master key (which used to travel as
            // ?api_key=...&email=...).
            // (2026-12-12) The old plain <img> became an interactive editor:
            // .img-viewer (scroll/zoom/pan host) > .img-stage > <canvas>.
            // setupImageTools() (preview-image-tools.js) loads the file into an
            // offscreen model canvas and blits it here; the toolbar next to the file
            // name offers rotate/flip/crop/copy/draw/revert/save.
            const imgUrl = await buildAuthedUrl(`/api/download?path=${encodeURIComponent(this.currentFile.path)}&inline=true`);
            html = `
                <div class="img-viewer" id="imgViewer">
                    <div class="img-stage">
                        <canvas id="imgCanvas"></canvas>
                    </div>
                </div>
                <!-- Rich metadata card (size on disk, resolution, EXIF, GPS + Google Maps link).
                     Filled in asynchronously by loadImageMetadata() - preview-image-meta.js -->
                <div class="preview-image-resolution img-meta-card" id="previewImageMeta">
                    <span>📐 Image: ${this.escapeHtml(filename)}</span>
                    <span class="img-meta-loading">Loading metadata\u2026</span>
                </div>
            `;
            // Setup runs after innerHTML is applied (bottom of this method).
            this._pendingImageSetup = { url: imgUrl, filename };

        } else if (this.isExtractedView) {
            // ADDED 2026-10-24: .docx shown as extracted plain text (read-only, no line
            // numbers - the extraction is a document view, not source code).
            html = `
                <div class="preview-text-display${wrap ? ' preview-wrap' : ''}" id="previewTextDisplay">${this.escapeHtml(content)}</div>
            `;
        } else if (this.currentHighlighter && schema) {
            const highlighted = this.currentHighlighter.highlight(content, schema);
            const lines = content.split('\n');
            const lineNumbers = lines.map((_, i) => `<span>${i + 1}</span>`).join('');
            html = `
                <div class="preview-with-line-numbers${wrap ? ' wrap-mode' : ''}"${wrap ? ` style="--ln-digits:${String(lines.length).length}"` : ''}>
                    <div class="line-numbers">${lineNumbers}</div>
                    <div class="preview-text-display" id="previewTextDisplay">${highlighted}</div>
                </div>
            `;
        } else {
            // SYNC FIX (2026-07-15): gutter is built from content.split('\n') and the text pane
            // renders the SAME string -> one visual row per source line.
            // (the old replace(/\n/g, '<br>') doubled every newline, so numbers drifted).
            const lines = content.split('\n');
            const lineNumbers = lines.map((_, i) => `<span>${i + 1}</span>`).join('');

            if (wrap) {
                // Wrap mode: mirror syntax/base.js - one <div> per source line ('&nbsp;'
                // keeps empty lines at full row height) so the CSS counter gutter lines up.
                const wrapped = lines.map(line =>
                    `<div>${line.length > 0 ? this.escapeHtml(line) : '&nbsp;'}</div>`
                ).join('');
                html = `
                    <div class="preview-with-line-numbers wrap-mode" style="--ln-digits:${String(lines.length).length}">
                        <div class="line-numbers">${lineNumbers}</div>
                        <div class="preview-text-display" id="previewTextDisplay">${wrapped}</div>
                    </div>
                `;
            } else {
                html = `
                    <div class="preview-with-line-numbers">
                        <div class="line-numbers">${lineNumbers}</div>
                        <div class="preview-text-display" id="previewTextDisplay">${this.escapeHtml(content)}</div>
                    </div>
                `;
            }
        }

        this.previewContent.innerHTML = html;

        // (2026-12-12) Image editor: the viewer markup is live now - load the file
        // into the model canvas and wire zoom/pan/tools (preview-image-tools.js).
        if (this._pendingImageSetup) {
            const pending = this._pendingImageSetup;
            this._pendingImageSetup = null;
            this.setupImageTools(pending.url, pending.filename);
        }

        // ADDED 2026-10-24: re-add the .docx read-only banner here (not in loadFile) so it
        // survives re-renders - renderPreview() wipes innerHTML on every schema change.
        if (this.isExtractedView) {
            const banner = document.createElement('div');
            banner.style.cssText = 'padding:8px 14px;margin-bottom:8px;border-radius:6px;' +
                'background:rgba(255,193,7,0.12);border:1px solid rgba(255,193,7,0.4);' +
                'font-size:12px;color:#ffc107;';
            banner.textContent = '\u{1F4C4} .docx - extracted text view (read-only). Edit the file in Word/LibreOffice.';
            this.previewContent.prepend(banner);
        }

        // ADDED (2026-09-18): fetch + render the rich metadata card for images.
        // Fire-and-forget: the <img> above is already visible; a slow/failed request
        // only affects the small row below it (stale-guarded inside).
        if (isImage && this.currentFile) {
            this.loadImageMetadata(this.currentFile.path, filename);
        }

        if (schema && this.previewContent) {
            this.previewContent.style.backgroundColor = schema.background;
            this.previewContent.style.color = schema.text;
        }

        const display = document.getElementById('previewTextDisplay');
        if (display) {
            display.setAttribute('data-raw-content', content);
        }
    },

    /**
     * Reapply syntax highlighting (called when schema changes)
     */
    reapplyHighlighting() {
        if (this.currentContent && this.currentFile && !this.isDiffMode && !this.isEditing) {
            // 2026-10-03: renderPreview is async (media token mint); callers are sync
            // event handlers -> fire-and-forget with a catch.
            // SYNC FIX (2026-07-15): keep the user's scroll position across the re-render.
            const scrollTop = this.previewContent ? this.previewContent.scrollTop : 0;
            void this.renderPreview(this.currentContent, this.currentFile.name)
                .then(() => { if (this.previewContent) this.previewContent.scrollTop = scrollTop; })
                .catch(e => console.error('[Preview] reapplyHighlighting render failed:', e));
        }
    },

    /**
     * Update preview UI elements
     * @param {string} filename - File name
     */
    updatePreviewUI(filename) {
        if (this.previewFilename) {
            this.previewFilename.textContent = filename;
            // (2026-12-12) textContent wipes the image toolbar - put it back for the
            // current image right after the name (renderImageToolbar de-dupes).
            if (this._img && this._img.seq === this._loadSeq) {
                this.renderImageToolbar(filename);
            }
        }

        const editBtn = document.getElementById('previewEditBtn');
        const compareBtn = document.getElementById('previewCompareBtn');
        const downloadBtn = document.getElementById('previewDownloadBtn');

        // (2026-12-10) Edit is offered for EVERY file the preview loaded as text -
        // extensionless files (.gitignore, LICENSE, Makefile), .bat, .toml, anything.
        // Only these stay read-only in the preview: images and PDFs (rendered as
        // <img>/<iframe>, no text loaded), .docx (extracted text - saving would
        // corrupt the ZIP) and real binaries (backend sniff, this.isBinary).
        const ext = filename.split('.').pop().toLowerCase();
        const imageExtensions = ['png', 'jpg', 'jpeg', 'jpe', 'jfif', 'gif', 'webp', 'bmp', 'dib', 'tif', 'tiff', 'ico', 'icns', 'svg', 'svgz', 'avif', 'apng', 'tga', 'ras', 'pcx', 'hdr', 'qoi'];
        const isImage = imageExtensions.includes(ext) || this.isImage;
        const isPdf = this.pdfExtensions.includes(ext);
        const isDocx = ext === 'docx';
        const isEditable = !isImage && !isPdf && !isDocx && !this.isBinary
                           && this.currentContent !== null && this.currentContent !== undefined;
        const isPyFile = filename.toLowerCase().endsWith('.py');

        if (editBtn) {
            editBtn.style.display = isEditable ? 'flex' : 'none';
        }
        if (compareBtn) compareBtn.style.display = 'flex';
        if (downloadBtn) downloadBtn.style.display = 'flex';

        // Run button for .py files
        const runBtn = document.getElementById('previewRunBtn');
        if (runBtn) {
            runBtn.style.display = isPyFile ? 'flex' : 'none';
        }
    },

    /**
     * Show preview panel
     */
    showPreviewPanel() {
        // BUG FIX (2026-08-27): never fight a close that is in progress - the panel
        // must stay closed until the user explicitly opens another file.
        if (this._closing) return;
        if (this.previewPanel && this.previewPanel.classList.contains('collapsed')) {
            this.previewPanel.classList.remove('collapsed');

            const savedWidth = localStorage.getItem('previewPanelWidth');
            if (savedWidth) {
                this.previewPanel.style.width = savedWidth + 'px';
            }
        }
    },

    /**
     * Show loading indicator
     */
    showLoading() {
        if (this.previewContent) {
            this.previewContent.innerHTML = `
                <div class="preview-empty">
                    <div class="loading-spinner"></div>
                    <p>Loading file...</p>
                </div>
            `;
        }
    },

    /**
     * Show error message
     * @param {string} message - Error message
     */
    showError(message) {
        if (this.previewContent) {
            this.previewContent.innerHTML = `
                <div class="preview-empty">
                    <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1">
                        <circle cx="12" cy="12" r="10"></circle>
                        <line x1="12" y1="8" x2="12" y2="12"></line>
                        <line x1="12" y1="16" x2="12.01" y2="16"></line>
                    </svg>
                    <p style="color: var(--danger);">${this.escapeHtml(message)}</p>
                </div>
            `;
        }
    }
});
