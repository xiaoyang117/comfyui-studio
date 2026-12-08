import {renderGeneration, renderModelConfig} from '/assets/plugin-api.js';

export function renderPage({key,redraw}) {
  return renderGeneration(key,redraw,{
    title: '角色生成',
    llm: {optimize:true, reference:true},
    compose: ({model, prompt, characters, output, sampling, lora, reference})=>[model, prompt, characters, output, sampling, lora, reference],
  });
}

export function renderConfig({module,redraw}) {
  return renderModelConfig(module,redraw);
}
