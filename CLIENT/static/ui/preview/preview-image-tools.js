/**
 * preview/preview-image-tools.js - image preview editing model + toolbar
 *
 * Toolbar (next to the image name in the filename row): rotate 90, flip horizontal,
 * crop, copy region, pencil (color palette + sizes), revert, save.
 * The edited image lives in an offscreen native-resolution canvas (this._img.model);
 * the visible <canvas> is a zoomed blit of it. Mouse wheel zooms, mouse3 drags pan,
 * crop/copy/draw selections are wired in preview-image-interact.js.
 */
import { PreviewManager } from './preview-class.js';

Object.assign(PreviewManager.prototype, {
    /**
     * Build the editing model for the image currently rendered in #imgViewer.
     * @param {string} imgUrl - authed URL of the file (media token)
     * @param {string} filename
     */
    setupImageTools(imgUrl, filename) {
        const viewer = document.getElementById('imgViewer');
        const canvas = document.getElementById('imgCanvas');
        if (!viewer || !canvas) return;

        const seq = this._loadSeq;
        const tools = this._img = {
            seq,
            filename,
            original: null,   // original (last saved) HTMLImageElement - revert target
            model: document.createElement('canvas'), // current edits, native px
            zoom: 1,
            fitMode: true,    // auto-fit until the user zooms with the wheel
            tool: null,       // null | 'crop' | 'copy' | 'draw'
            color: '#ff3b30',
            penSize: 4,
            dirty: false,
            viewer, canvas,
            ctx: canvas.getContext('2d'),
        };

        const img = new Image();
        img.onload = () => {
            if (seq !== this._loadSeq || this._img !== tools) return;
            tools.original = img;
            tools.model.width = img.naturalWidth;
            tools.model.height = img.naturalHeight;
            tools.model.getContext('2d').drawImage(img, 0, 0);
            this._imgBlit();
            this._imgFitWhenVisible();
            this._imgBindInteractions();
            this.renderImageToolbar(filename);
        };
        img.onerror = () => {
            if (seq === this._loadSeq) this.showNotification('Failed to load image', 'error');
        };
        img.src = imgUrl;
    },

    /** Copy the whole model canvas onto the visible canvas (1:1 device pixels). */
    _imgBlit() {
        const t = this._img;
        if (!t || !t.original) return;
        const c = t.canvas;
        if (c.width !== t.model.width || c.height !== t.model.height) {
            c.width = t.model.width;
            c.height = t.model.height;
        }
        t.ctx.clearRect(0, 0, c.width, c.height);
        t.ctx.drawImage(t.model, 0, 0);
    },

    /** Fit the image into the viewer (never upscale beyond 1). */
    _imgFitView() {
        const t = this._img;
        if (!t || !t.original) return;
        const vw = t.viewer.clientWidth;
        const vh = t.viewer.clientHeight;
        // A collapsed preview panel gives the viewer a 0x0 box; dividing by it produced a
        // nonsense zoom that the 0.02 floor then made permanent (image shown at 2%).
        if (vw <= 0 || vh <= 0) return;
        const pad = 40;
        const fitW = (vw - pad) / t.model.width;
        const fitH = (vh - pad) / t.model.height;
        this._imgSetZoom(Math.min(1, fitW, fitH));
    },

    /**
     * Fit as soon as the viewer has a real box, and keep it fitted while the viewer is
     * resized - but only until the user takes over the zoom with the wheel.
     * loadFile() renders the image BEFORE showPreviewPanel(), and the panel animates its
     * width (0 -> 400px, 0.3s), so the first non-zero size is NOT the final size: the
     * observer must stay attached, otherwise the image is fitted to a mid-animation box.
     */
    _imgFitWhenVisible() {
        const t = this._img;
        if (!t || !t.original) return;
        if (t.viewer.clientWidth > 0 && t.viewer.clientHeight > 0) this._imgFitView();
        if (t._fitObserver) return;
        t._fitObserver = new ResizeObserver(() => {
            if (this._img !== t || !t.original) {
                t._fitObserver.disconnect();
                t._fitObserver = null;
                return;
            }
            if (!t.fitMode) return;                 // user zoomed manually - leave it alone
            if (t.viewer.clientWidth > 0 && t.viewer.clientHeight > 0) this._imgFitView();
        });
        t._fitObserver.observe(t.viewer);
    },

    /**
     * Replace the model canvas with a new one of the given size and run a draw
     * callback on its context (rotate/flip/crop all go through here).
     */
    _imgRebuildModel(w, h, drawFn) {
        const t = this._img;
        const next = document.createElement('canvas');
        next.width = w;
        next.height = h;
        // rotate/flip draw through a translate + rotate/scale transform, and a canvas
        // context keeps that transform for the rest of its life. Restore identity BEFORE
        // the canvas becomes the model, otherwise every later pen stroke is mapped into
        // rotated/mirrored coordinates and the stroke blit refreshes the wrong strip
        // (symptom: letterboxed drawing - the stroke never shows up where the cursor is).
        const nctx = next.getContext('2d');
        nctx.save();
        drawFn(nctx, t.model);
        nctx.restore();
        nctx.setTransform(1, 0, 0, 1, 0, 0);
        t.model = next;
        t.dirty = true;
        this._imgBlit();
        this._imgUpdateBadge();
    },

    rotate90() {
        const t = this._img;
        if (!t || !t.original) return;
        const srcW = t.model.width;
        const srcH = t.model.height;
        // Clockwise quarter turn maps source (x,y) to (srcH-1-y, x), so the new canvas
        // is srcH wide: translate the origin to (srcH,0) BEFORE rotating, otherwise the
        // whole image is drawn outside the new canvas (blank result).
        this._imgRebuildModel(srcH, srcW, (ctx, src) => {
            ctx.translate(srcH, 0);
            ctx.rotate(Math.PI / 2);
            ctx.drawImage(src, 0, 0);
        });
        this._imgFitView();            // axes swapped - refit so it stays visible
    },

    flipHorizontal() {
        const t = this._img;
        if (!t || !t.original) return;
        const w = t.model.width, h = t.model.height;
        this._imgRebuildModel(w, h, (ctx, src) => {
            ctx.translate(w, 0);
            ctx.scale(-1, 1);
            ctx.drawImage(src, 0, 0);
        });
    },

    /** Keep only the given native-pixel rectangle as the new image. */
    cropTo(x, y, w, h) {
        const t = this._img;
        if (!t || !t.original || w < 2 || h < 2) return;
        this._imgRebuildModel(w, h, (ctx, src) => {
            ctx.drawImage(src, x, y, w, h, 0, 0, w, h);
        });
        this._imgFitView();
    },

    /** Export a native-pixel region as a PNG blob (copy-to-clipboard path). */
    regionBlob(x, y, w, h) {
        const t = this._img;
        if (!t || !t.original || w < 1 || h < 1) return Promise.resolve(null);
        const tmp = document.createElement('canvas');
        tmp.width = w;
        tmp.height = h;
        tmp.getContext('2d').drawImage(t.model, x, y, w, h, 0, 0, w, h);
        return new Promise(resolve => tmp.toBlob(b => resolve(b), 'image/png'));
    },

    /** Discard all unsaved tool edits - back to the last saved image. */
    revertImage() {
        const t = this._img;
        if (!t || !t.original) return;
        t.model.width = t.original.naturalWidth;
        t.model.height = t.original.naturalHeight;
        t.model.getContext('2d').drawImage(t.original, 0, 0);
        t.dirty = false;
        this._imgBlit();
        this._imgFitView();
        this._imgUpdateBadge();
        this.showNotification('Image reverted to saved version', 'info');
    },

    /** Overwrite the file on disk with the current model (PNG). */
    async saveImage() {
        const t = this._img;
        if (!t || !t.original || !this.currentFile) return;
        try {
            const dataUrl = t.model.toDataURL('image/png');
            const response = await fetch('/api/save-image', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path: this.currentFile.path, data: dataUrl })
            });
            if (!response.ok) {
                let detail = 'HTTP ' + response.status;
                try { detail = (await response.json()).detail || detail; } catch (e) { /* keep status */ }
                throw new Error(detail);
            }
            // The saved bytes become the new revert target.
            const saved = new Image();
            await new Promise((res, rej) => { saved.onload = res; saved.onerror = rej; saved.src = dataUrl; });
            t.original = saved;
            t.dirty = false;
            this._imgUpdateBadge();
            this.showNotification('Image saved', 'success');
            if (typeof loadTree === 'function' && typeof currentTreePath !== 'undefined') {
                loadTree(currentTreePath);
            }
            if (this.currentFile) this.loadImageMetadata(this.currentFile.path, t.filename);
        } catch (e) {
            this.showNotification('Save image failed: ' + (e.message || e), 'error');
        }
    },

    /** Show/hide the unsaved-edits badge on the toolbar. */
    _imgUpdateBadge() {
        const t = this._img;
        if (!t) return;
        const badge = document.getElementById('imgDirtyBadge');
        if (badge) badge.style.display = t.dirty ? 'inline' : 'none';
    },

    /** Activate/deactivate a selection or draw tool (crop/copy/draw). */
    _imgSetTool(tool) {
        const t = this._img;
        if (!t) return;
        t.tool = (t.tool === tool) ? null : tool;
        ['crop', 'copy', 'draw'].forEach(name => {
            const b = document.getElementById('imgTool' + name.charAt(0).toUpperCase() + name.slice(1));
            if (b) b.classList.toggle('active', t.tool === name);
        });
        const viewer = t.viewer;
        viewer.classList.toggle('img-tool-crop', t.tool === 'crop');
        viewer.classList.toggle('img-tool-copy', t.tool === 'copy');
        viewer.classList.toggle('img-tool-draw', t.tool === 'draw');
    },

    /**
     * Render the toolbar into the filename row (#previewFilename), right after the
     * file name. Called after every image render so it survives re-renders.
     */
    renderImageToolbar(filename) {
        if (!this.previewFilename) return;
        const t = this._img;
        if (!t || t.seq !== this._loadSeq) return;   // not an image (or stale)

        const btn = (id, title, svg, handler, tool) => {
            const b = document.createElement('button');
            b.type = 'button';
            b.className = 'img-tool-btn' + (tool ? ' img-tool-toggle' : '');
            b.id = id;
            b.title = title;
            b.innerHTML = svg;
            if (tool && t.tool === tool) b.classList.add('active');
            b.onclick = () => handler();
            return b;
        };
        const S = (inner) => `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${inner}</svg>`;

        const bar = document.createElement('div');
        bar.className = 'img-toolbar';
        // Re-render safe: drop any toolbar from a previous call first.
        const old = this.previewFilename.querySelector('.img-toolbar');
        if (old) old.remove();
        bar.appendChild(btn('imgToolRotate', 'Rotate 90° clockwise (repeatable)',
            S('<path d="M21 12a9 9 0 1 1-3-6.7"/><polyline points="21 3 21 9 15 9"/>'), () => this.rotate90()));
        bar.appendChild(btn('imgToolFlip', 'Flip horizontal (combine with rotate for other axes)',
            S('<path d="M12 3v18"/><path d="M16 8h4l-4-4v4zm0 8h4l-4 4v-4z"/><path d="M8 8H4l4-4v4zm0 8H4l4 4v-4z"/>'), () => this.flipHorizontal()));
        bar.appendChild(btn('imgToolCrop', 'Crop - drag a zone, it becomes the image',
            S('<path d="M6 2v14a2 2 0 0 0 2 2h14"/><path d="M18 22V8a2 2 0 0 0-2-2H2"/>'),
            () => this._imgSetTool('crop'), 'crop'));
        bar.appendChild(btn('imgToolCopy', 'Copy region - drag a zone, copies it to clipboard',
            S('<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>'),
            () => this._imgSetTool('copy'), 'copy'));
        bar.appendChild(btn('imgToolDraw', 'Pencil - draw on the image',
            S('<path d="M12 19l7-7 3 3-7 7-3-3z"/><path d="M18 13l-1.5-7.5L2 2l3.5 14.5L13 18l5-5z"/>'),
            () => this._imgSetTool('draw'), 'draw'));

        // Color palette + pencil size (used by the pencil tool).
        const color = document.createElement('input');
        color.type = 'color';
        color.id = 'imgToolColor';
        color.className = 'img-tool-color';
        color.value = t.color;
        color.title = 'Pencil color';
        color.oninput = () => { t.color = color.value; };
        bar.appendChild(color);

        const size = document.createElement('select');
        size.id = 'imgToolSize';
        size.className = 'img-tool-size';
        size.title = 'Pencil size (px)';
        size.innerHTML = [1, 2, 4, 8, 16, 32].map(s =>
            `<option value="${s}"${s === t.penSize ? ' selected' : ''}>${s}px</option>`).join('');
        size.onchange = () => { t.penSize = parseInt(size.value, 10) || 4; };
        bar.appendChild(size);

        bar.appendChild(btn('imgToolRevert', 'Revert - discard edits since last save',
            S('<path d="M3 7v6h6"/><path d="M21 17a9 9 0 0 0-15-6.7L3 13"/>'), () => this.revertImage()));
        bar.appendChild(btn('imgToolSave', 'Save - overwrite the file with the current image',
            S('<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/>'), () => this.saveImage()));

        const badge = document.createElement('span');
        badge.id = 'imgDirtyBadge';
        badge.className = 'img-dirty-badge';
        badge.title = 'Unsaved edits';
        badge.textContent = '●';
        badge.style.display = t.dirty ? 'inline' : 'none';
        bar.appendChild(badge);

        this.previewFilename.appendChild(bar);
    }
});
