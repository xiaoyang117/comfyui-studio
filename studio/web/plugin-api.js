// Stable UI helpers available to local plugin assets (plugin API version 1).
export {button, el, input, row, grid, select, hint, dialog, notice} from './ui.js';

// Plugins choose the visible blocks and may opt into the framework's LLM tools.
export {renderDrawing as renderGeneration} from './drawing.js';
export {draftFor as modelDraft} from './drawing.js';
export {renderModelConfig} from './settings.js';
