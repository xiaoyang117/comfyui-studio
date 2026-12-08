"""Build shared loader/sampler nodes and delegate model graphs to plugins."""
import json
from pathlib import Path
from typing import Optional

from .model_profiles import PROFILES, backend_spec
from .plugin_registry import plugin_for_profile, plugin_for_backend
from .plugin_api import WorkflowContext

WORKFLOW_TEMPLATE = Path(__file__).resolve().parent / 'workflows' / 'txt2img.json'


class WorkflowMixin:
    def _build_graph(self, unet: str, clip: str, clip_type: str, vae: str, weight_dtype: str, positive: str, negative: str, width: int, height: int, batch: int, seed: int, steps: int, cfg_scale: float, sampler: str, scheduler: str, loras: Optional[list[dict]]=None, input_image: Optional[str]=None, denoise: float=1.0, mask_image: Optional[str]=None, img2img_backend: str='standard', reference_images: Optional[list[str]]=None, profile=None, preserve_alpha: bool=False, moss_guidance_end: Optional[float]=None, guidance_end: Optional[float]=None) -> dict:
        graph = json.loads(WORKFLOW_TEMPLATE.read_text(encoding='utf-8'))
        replacements = {'__UNET__':unet, '__CLIP__':clip, '__CLIP_TYPE__':clip_type, '__VAE__':vae,
            '__WEIGHT_DTYPE__':weight_dtype, '__POSITIVE__':positive, '__NEGATIVE__':negative,
            '__WIDTH__':width, '__HEIGHT__':height, '__BATCH__':batch, '__SEED__':seed,
            '__STEPS__':steps, '__CFG__':cfg_scale, '__SAMPLER__':sampler, '__SCHEDULER__':scheduler}
        for node in graph.values():
            for key,value in node.get('inputs',{}).items():
                if isinstance(value,str) and value in replacements:
                    node['inputs'][key] = replacements[value]
        profile = profile or PROFILES['generic']
        backend = img2img_backend
        if backend_spec(profile.backend).native:
            backend = profile.backend
        spec = backend_spec(backend)
        # Mask IDs are reserved before plugins allocate dynamic nodes.
        if mask_image and input_image:
            graph['12'] = {'class_type':'LoadImage','inputs':{'image':mask_image}}
            graph['13'] = {'class_type':'ImageToMask','inputs':{'image':['12',0],'channel':'red'}}
            graph['14'] = {'class_type':'ImageCompositeMasked','inputs':{'destination':['17',0],'source':['8',0],'x':0,'y':0,'resize_source':False,'mask':['13',0]}}
            graph['17'] = {'class_type':'RepeatImageBatch','inputs':{'image':['10',0],'amount':batch}}
            graph['9']['inputs']['images'] = ['14',0]
        image_nodes = []
        if input_image:
            graph['10'] = {'class_type':'LoadImage','inputs':{'image':input_image}}
            image_nodes.append('10')
            for index,reference in enumerate(reference_images or []):
                node_id = str(15+index if index<2 else 20+index-2)
                graph[node_id] = {'class_type':'LoadImage','inputs':{'image':reference}}
                image_nodes.append(node_id)
        image_links = [[node_id,0] for node_id in image_nodes]
        if input_image and not spec.native:
            graph['6'] = {'class_type':'VAEEncode','inputs':{'pixels':image_links[0],'vae':['3',0]}}
            if mask_image:
                graph['6'] = {'class_type':'VAEEncodeForInpaint','inputs':{'pixels':image_links[0],'vae':['3',0],'mask':['13',0],'grow_mask_by':6}}
            graph['11'] = {'class_type':'RepeatLatentBatch','inputs':{'samples':['6',0],'amount':batch}}
            graph['7']['inputs'].update(latent_image=['11',0],denoise=denoise)
        def finish(workflow):
            if spec.native:
                workflow['7']['inputs']['denoise'] = 1.0
            self._apply_loras(workflow, loras or [])
            return workflow

        ctx = WorkflowContext(graph,profile,backend,positive,negative,width,height,batch,input_image,
                              image_nodes,image_links,preserve_alpha,guidance_end if guidance_end is not None else moss_guidance_end,
                              finalize=finish)
        plugin = plugin_for_backend(backend) or plugin_for_profile(profile)
        if plugin and plugin.build_graph:
            workflow = plugin.build_graph(ctx)
            if workflow is not None:
                if not isinstance(workflow, dict) or not workflow or any(
                        not isinstance(key, str) or not isinstance(node, dict)
                        or not isinstance(node.get('class_type'), str) or not isinstance(node.get('inputs'), dict)
                        for key, node in workflow.items()):
                    raise ValueError('模型模块返回了无效的工作流')
                return workflow
        # Compatibility for legacy modules that mutate in place or use the base graph.
        return ctx.finish()

    @staticmethod
    def _apply_loras(graph: dict, loras: list[dict]) -> None:
        """Chain LoraLoader nodes between the model/clip loaders and consumers."""
        if not loras:
            return
        prev_model, prev_clip = (['1', 0], ['2', 0])
        next_id = max((int(k) for k in graph if str(k).isdigit()), default=0) + 1
        for lora in loras:
            node_id = str(next_id)
            next_id += 1
            graph[node_id] = {'class_type': 'LoraLoader', 'inputs': {'lora_name': lora['name'], 'strength_model': lora['strength_model'], 'strength_clip': lora['strength_clip'], 'model': prev_model, 'clip': prev_clip}}
            prev_model, prev_clip = ([node_id, 0], [node_id, 1])
        for node in graph.values():
            inputs = node.get('inputs', {})
            if node.get('class_type') == 'LoraLoader':
                continue
            for key, value in list(inputs.items()):
                if value == ['1', 0]:
                    inputs[key] = prev_model
                elif value == ['2', 0]:
                    inputs[key] = prev_clip
