/**
 * preview/preview-load.js - loadFile (stale-async guards) + compare button
 *
 * Split from static/ui/preview.js (2026-09-18). Phase 1: verbatim method cut - no behavior change.
 * Entry point: preview-manager.js (loaded as <script type="module">).
 */

import { PreviewManager } from './preview-class.js';

Object.assign(PreviewManager.prototype, {
    setupCompareButton() {
        const compareBtn = document.getElementById('previewCompareBtn');
        if (compareBtn) {
            compareBtn.onclick = () => this.startComparison();
        }
    },
    
    /**
     * Load and preview a file
     * @param {string} filePath - Path to the file
     * @param {string} filename - Name of the file
     */
    async loadFile(filePath, filename) {
        // BUG FIX (2026-08-27): a new user-initiated open cancels any pending close.
        this._closing = false;
        const loadSeq = ++this._loadSeq;
        this.isExtractedView = false;  // ADDED 2026-10-24 (docx extracted-view flag)
        this.isBinary = false;         // (2026-12-10) binary sniff flag - hides Edit (see updatePreviewUI)
        this.isImage = false;          // (2026-12-11) magic-bytes image flag - renders <img> even for wrong extensions
        // (2026-12-12) drop the previous image editor model (memory) and stop its
        // auto-fit observer (preview-image-tools.js keeps one per image).
        if (this._img && this._img._fitObserver) {
            this._img._fitObserver.disconnect();
            this._img._fitObserver = null;
        }
        this._img = null;
        this.currentFile = { path: filePath, name: filename };
        
        this.showLoading();
        
        // Exit diff mode if active
        if (this.isDiffMode && window.DiffUI) {
            window.DiffUI.exit();
            this.isDiffMode = false;
        }
        
        try {
            // Check if this is a PDF file
            const ext = filename.split('.').pop().toLowerCase();
            const isPdf = this.pdfExtensions.includes(ext);
            
            if (isPdf) {
                // BUG FIX (2026-08-27): stale async load -> user closed in the meantime.
                if (loadSeq !== this._loadSeq || this._closing) return;
                // For PDFs, render directly as iframe - don't fetch as text content
                this.currentContent = null;
                this.originalContent = null;
                this.currentHighlighter = null;
                await this.renderPreview(null, filename);  // 2026-10-03: async now (media token)
                this.updatePreviewUI(filename);
                this.showPreviewPanel();
                this.isDiffMode = false;
                
                // Hide diff UI elements
                const diffContainer = document.getElementById('diffContainer');
                const diffToolbar = document.getElementById('diffToolbar');
                const diffUnified = document.getElementById('diffUnifiedContainer');
                const previewContent = document.getElementById('previewContent');
                
                if (diffContainer) diffContainer.style.display = 'none';
                if (diffUnified) diffUnified.style.display = 'none';
                if (diffToolbar) diffToolbar.style.display = 'none';
                if (previewContent) previewContent.style.display = 'block';
                return;
            }
            
            const response = await fetch(`/api/file-content?path=${encodeURIComponent(filePath)}`);
            if (!response.ok) throw new Error('Failed to load');
            const data = await response.json();

            // BUG FIX (2026-08-27): the fetch above is awaited, so the user may have
            // clicked Close while it was in flight. A stale result must NOT re-open
            // the panel - that was the "close sometimes reopens" bug.
            if (loadSeq !== this._loadSeq || this._closing) return;

            // (2026-12-11) Images: the backend sniffed the magic bytes and flagged the
            // file as an image. Render it as a picture (extension-agnostic) via the
            // image branch of renderPreview; Edit stays hidden.
            if (data.image) {
                this.isImage = true;
                this.currentContent = null;
                this.originalContent = null;
                this.currentHighlighter = null;
                await this.renderPreview(null, filename);
                this.updatePreviewUI(filename);
                this.showPreviewPanel();
                this.isDiffMode = false;
                const diffContainer = document.getElementById('diffContainer');
                const diffToolbar = document.getElementById('diffToolbar');
                const diffUnified = document.getElementById('diffUnifiedContainer');
                const previewContent = document.getElementById('previewContent');
                if (diffContainer) diffContainer.style.display = 'none';
                if (diffUnified) diffUnified.style.display = 'none';
                if (diffToolbar) diffToolbar.style.display = 'none';
                if (previewContent) previewContent.style.display = 'block';
                return;
            }

            // (2026-12-10) Binary content: the backend sniffed NUL bytes and sent no
            // text. Show a clear notice instead of decoded garbage; Edit stays hidden.
            if (data.binary) {
                this.isBinary = true;
                this.currentContent = null;
                this.originalContent = null;
                this.currentHighlighter = null;
                this.previewContent.innerHTML = `
                    <div class="preview-empty">
                        <p>Binary file - text preview not available.</p>
                        <p style="color: var(--text-muted); font-size: 12px;">Use Download to view it in an external app.</p>
                    </div>
                `;
                this.updatePreviewUI(filename);
                this.showPreviewPanel();
                this.isDiffMode = false;
                return;
            }

            // ADDED 2026-10-24: for .docx the backend sends extracted plain text in
            // "content" (read-only view). Edit stays hidden for .docx (saving the
            // extracted text back would corrupt the document).
            this.isExtractedView = !!data.extracted;
            this.currentContent = data.content;
            this.originalContent = this.currentContent;
            
            if (window.SyntaxRegistry) {
                this.currentHighlighter = window.SyntaxRegistry.getHighlighterForFile(filename);
            }
            
            await this.renderPreview(this.currentContent, filename);  // 2026-10-03: async now (media token)
            this.updatePreviewUI(filename);
            this.showPreviewPanel();
            this.isDiffMode = false;
            
            // Hide diff UI elements
            const diffContainer = document.getElementById('diffContainer');
            const diffToolbar = document.getElementById('diffToolbar');
            const diffUnified = document.getElementById('diffUnifiedContainer');
            const previewContent = document.getElementById('previewContent');
            
            if (diffContainer) diffContainer.style.display = 'none';
            if (diffUnified) diffUnified.style.display = 'none';
            if (diffToolbar) diffToolbar.style.display = 'none';
            if (previewContent) previewContent.style.display = 'block';
            
        } catch (e) {
            console.error('[PreviewManager] Failed to load file:', e);
            this.showError(`Failed to load file: ${filename}`);
        }
    }
});
