(() => {
  try {
    document.documentElement.dataset.theme = localStorage.getItem('studio.theme.v1') === 'light' ? 'light' : 'dark';
  } catch {
    document.documentElement.dataset.theme = 'dark';
  }
})();

// Restore the desktop preference before paint. A mobile drawer is never persisted.
(() => {
  const html=document.documentElement, key='studio.sidebar.desktop.v1';
  try { if(localStorage.getItem(key)==='collapsed')html.dataset.sidebarDesktop='collapsed'; } catch { /* Storage is optional. */ }
  document.addEventListener('DOMContentLoaded',()=>{
    const panel=document.getElementById('workspace-sidebar'), main=document.getElementById('workspace-main');
    if(!panel||!main)return;
    const opener=document.getElementById('sidebar-open'), closer=document.getElementById('sidebar-close'), shade=document.getElementById('sidebar-shade');
    const media=window.matchMedia('(max-width: 860px)');let drawer=false;
    function sync(){
      const mobile=media.matches, expanded=mobile?drawer:html.dataset.sidebarDesktop!=='collapsed';
      html.dataset.sidebarMobile=mobile&&drawer?'open':'closed';
      main.inert=mobile&&drawer;panel.inert=!expanded;
      for(const b of [opener,closer])b.setAttribute('aria-expanded',String(expanded));
      if(mobile&&drawer){panel.setAttribute('role','dialog');panel.setAttribute('aria-modal','true');}
      else {panel.removeAttribute('role');panel.removeAttribute('aria-modal');}
    }
    function set(open){
      if(media.matches)drawer=open;
      else {html.dataset.sidebarDesktop=open?'open':'collapsed';try{localStorage.setItem(key,html.dataset.sidebarDesktop);}catch{}}
      sync();(open?closer:opener).focus({preventScroll:true});
    }
    const dismiss=()=>{if(media.matches&&drawer)set(false);};
    opener.addEventListener('click',()=>set(true));closer.addEventListener('click',()=>set(false));shade.addEventListener('click',dismiss);
    panel.addEventListener('click',event=>{if(event.target.closest('a[href^="#"]')&&!event.ctrlKey&&!event.metaKey&&!event.shiftKey&&!event.altKey)dismiss();});
    window.addEventListener('hashchange',dismiss);
    panel.addEventListener('keydown',event=>{
      if(!media.matches||!drawer)return;
      if(event.key==='Escape'){event.preventDefault();dismiss();return;}
      if(event.key!=='Tab')return;
      const stops=panel.querySelectorAll('a[href],button:not([disabled])'),first=stops[0],last=stops[stops.length-1];
      if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}
      else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}
    });
    media.addEventListener('change',()=>{const wasInside=panel.contains(document.activeElement),wasOpener=document.activeElement===opener;drawer=false;sync();if(wasInside&&panel.inert)opener.focus({preventScroll:true});else if(wasOpener&&!panel.inert)closer.focus({preventScroll:true});});
    sync();
  },{once:true});
})();
