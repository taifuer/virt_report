const siteHeader=document.querySelector('.site-head');
// Progressive disclosure: without JavaScript the mobile navigation stays visible.
const siteMenuToggle=siteHeader?.querySelector('[data-site-menu-toggle]');
const siteNavigation=siteHeader?.querySelector('#site-navigation');
if(siteMenuToggle&&siteNavigation){
  const mobileNavigation=window.matchMedia('(max-width:860px)');
  const hoverNavigation=window.matchMedia('(hover:hover) and (pointer:fine)');
  const menus=[...siteNavigation.querySelectorAll('[data-nav-menu]')];
  let leaveTimer=0,hovered=null,openedByHover=null;
  const canHover=()=>hoverNavigation.matches&&!mobileNavigation.matches;
  const cancelLeave=()=>{window.clearTimeout(leaveTimer);leaveTimer=0};
  const closeOthers=(keep=null)=>{
    cancelLeave();
    if(openedByHover!==keep)openedByHover=null;
    for(const menu of menus)if(menu!==keep)menu.open=false;
  };
  for(const menu of menus){
    menu.addEventListener('pointerenter',event=>{
      if(!canHover()||event.pointerType==='touch')return;
      hovered=menu;
      closeOthers(menu);
      if(!menu.open){menu.open=true;openedByHover=menu}
    });
    menu.addEventListener('pointerleave',()=>{
      if(hovered!==menu)return;
      hovered=null;
      cancelLeave();
      if(!canHover())return;
      // Allow the pointer to cross the gap between the trigger and its panel.
      leaveTimer=window.setTimeout(()=>{
        if(!menu.contains(document.activeElement))menu.open=false;
        if(openedByHover===menu)openedByHover=null;
      },180);
    });
    menu.querySelector('summary').addEventListener('click',event=>{
      closeOthers(menu);
      // A mouse click immediately after hover keeps the panel open.
      if(canHover()&&event.detail>0&&openedByHover===menu&&menu.open)event.preventDefault();
      openedByHover=null;
    });
  }
  hoverNavigation.addEventListener('change',()=>{hovered=null;closeOthers()});
  const setSiteMenu=(expanded,restoreFocus=false)=>{
    siteNavigation.classList.toggle('is-open',expanded);
    siteMenuToggle.setAttribute('aria-expanded',String(expanded));
    siteMenuToggle.setAttribute('aria-label',expanded?'收起主菜单':'展开主菜单');
    hovered=null;
    closeOthers();
    const current=expanded&&menus.find(menu=>menu.querySelector('summary.on'));
    if(current)current.open=true;
    if(restoreFocus)siteMenuToggle.focus();
  };
  siteMenuToggle.hidden=false;
  siteHeader.classList.add('menu-ready');
  siteMenuToggle.addEventListener('click',()=>setSiteMenu(siteMenuToggle.getAttribute('aria-expanded')!=='true'));
  document.addEventListener('click',event=>{
    if(!menus.some(menu=>menu.contains(event.target))&&!siteMenuToggle.contains(event.target))closeOthers();
    if(mobileNavigation.matches&&!siteHeader.contains(event.target))setSiteMenu(false);
  });
  document.addEventListener('keydown',event=>{
    if(event.key!=='Escape')return;
    const current=menus.find(menu=>menu.open);
    if(current){event.preventDefault();closeOthers();current.querySelector('summary').focus()}
    else if(mobileNavigation.matches&&siteNavigation.classList.contains('is-open')){event.preventDefault();setSiteMenu(false,true)}
  });
  siteNavigation.addEventListener('click',event=>{
    if(event.target.closest('a'))setSiteMenu(false);
  });
  siteHeader.addEventListener('focusout',()=>{
    window.requestAnimationFrame(()=>{
      for(const menu of menus){
        if(menu.open&&menu!==hovered&&!menu.contains(document.activeElement))menu.open=false;
      }
      if(mobileNavigation.matches&&!siteHeader.contains(document.activeElement))setSiteMenu(false);
    });
  });
  mobileNavigation.addEventListener('change',()=>{
    const focused=document.activeElement;
    setSiteMenu(false);
    if(mobileNavigation.matches&&siteNavigation.contains(focused))siteMenuToggle.focus();
    else if(!mobileNavigation.matches&&focused===siteMenuToggle)(siteNavigation.querySelector('summary.on,.main-nav>a.on')||siteNavigation.querySelector('a'))?.focus();
  });
}
const reportToc=document.querySelector('[data-report-toc]');
const syncStickyOffsets=()=>{
  if(siteHeader)document.documentElement.style.setProperty('--site-header-height',`${Math.ceil(siteHeader.getBoundingClientRect().height)}px`);
  if(reportToc)document.documentElement.style.setProperty('--report-toc-height',`${Math.ceil(reportToc.getBoundingClientRect().height)}px`);
};
syncStickyOffsets();
window.addEventListener('resize',syncStickyOffsets);
if('ResizeObserver'in window){const stickyResize=new ResizeObserver(syncStickyOffsets);if(siteHeader)stickyResize.observe(siteHeader);if(reportToc)stickyResize.observe(reportToc)}
if(reportToc){
  const links=[...reportToc.querySelectorAll('a[href^="#"]')];
  const sections=links.map(link=>document.getElementById(link.hash.slice(1))).filter(Boolean);
  let activeId='',frame=0,projectFilter='all',itemFilter='all';
  const drawToc=()=>{
    const mobile=window.matchMedia('(max-width:860px)').matches;
    const offset=(siteHeader?.getBoundingClientRect().height||0)+(mobile?reportToc.getBoundingClientRect().height:0)+24;
    const visible=sections.filter(section=>!section.hidden);
    let current=visible[0];
    for(const section of visible){if(section.getBoundingClientRect().top<=offset)current=section}
    // A short last section cannot reach the sticky header on a tall screen.
    if(window.scrollY>0&&window.scrollY+window.innerHeight>=document.documentElement.scrollHeight-1){
      current=visible.at(-1);
    }
    const nextId=current?.id||'';
    links.forEach(link=>{
      const section=document.getElementById(link.hash.slice(1));link.hidden=!section||section.hidden;
      const active=!link.hidden&&link.hash===`#${nextId}`;link.classList.toggle('active',active);
      if(active){link.setAttribute('aria-current','location');if(mobile&&activeId!==nextId){const left=link.offsetLeft-reportToc.offsetLeft;reportToc.scrollTo({left:Math.max(0,left-(reportToc.clientWidth-link.offsetWidth)/2),behavior:'instant'})}}else link.removeAttribute('aria-current');
    });
    activeId=nextId;frame=0;
  };
  const requestTocDraw=()=>{if(!frame)frame=requestAnimationFrame(drawToc)};
  const reset=document.querySelector('[data-report-filter-reset]');
  const filters=document.querySelector('.report-filters');
  if(reset&&filters)filters.append(reset);
  const projects=[...document.querySelectorAll('.project-section')].map(section=>({
    section,
    items:[...section.querySelectorAll('.dyn')],
    heading:section.querySelector('.sec-title .count'),
    toc:links.find(link=>link.hash==='#'+section.id)?.querySelector('.count'),
    button:[...document.querySelectorAll('[data-project-filter]')].find(b=>b.dataset.projectFilter===section.dataset.project),
    name:section.querySelector('.sec-title span')?.textContent
  }));
  const total=projects.reduce((sum,project)=>sum+project.items.length,0);
  const applyFilters=()=>{
    let matched=0,other=0;
    projects.forEach(({section,items,heading,toc,button,name})=>{
      const inProject=projectFilter==='all'||section.dataset.project===projectFilter;
      let available=0;
      items.forEach(item=>{
        const match=itemFilter==='all'||item.dataset.category===itemFilter||
          (item.dataset.architectures||'').split(',').includes(itemFilter);
        item.hidden=!inProject||!match;
        if(match)available++;
        if(inProject&&item.dataset.category==='other')other++;
      });
      section.hidden=!inProject||!available;
      if(inProject)matched+=available;
      if(heading)heading.textContent=available+' 条精选';
      if(toc)toc.textContent=available;
      if(button&&name)button.textContent=name+' · '+available;
    });
    const otherButton=filters?.querySelector('[data-item-filter="other"]');
    if(otherButton)otherButton.textContent='其他 · '+other;
    if(reset)reset.hidden=projectFilter==='all'&&itemFilter==='all';
    const status=document.querySelector('[data-report-filter-status]'),empty=document.querySelector('[data-report-filter-empty]');
    if(status)status.textContent=`显示 ${matched} / ${total} 条精选`;
    if(empty)empty.hidden=matched>0;
    document.querySelectorAll('[data-project-filter]').forEach(button=>{const active=button.dataset.projectFilter===projectFilter;button.classList.toggle('active',active);button.setAttribute('aria-pressed',String(active))});
    document.querySelectorAll('[data-item-filter]').forEach(button=>{const active=button.dataset.itemFilter===itemFilter;button.classList.toggle('active',active);button.setAttribute('aria-pressed',String(active))});
    requestTocDraw();
  };
  const resetFilters=()=>{projectFilter='all';itemFilter='all';applyFilters()};
  const revealReportItem=()=>{
    let id;try{id=decodeURIComponent(location.hash.slice(1))}catch{return}
    const target=document.getElementById(id);
    if(!target?.matches('.dyn'))return;
    if(target.hidden||target.closest('.project-section')?.hidden)resetFilters();
    requestAnimationFrame(()=>target.scrollIntoView({block:'start',behavior:'instant'}));
  };
  document.querySelectorAll('[data-project-filter]').forEach(button=>button.addEventListener('click',()=>{projectFilter=button.dataset.projectFilter;applyFilters()}));
  document.querySelectorAll('[data-item-filter]').forEach(button=>button.addEventListener('click',()=>{itemFilter=button.dataset.itemFilter;applyFilters()}));
  reset?.addEventListener('click',()=>{
    resetFilters();
    filters?.querySelector('[data-project-filter="all"]')?.focus({preventScroll:true});
  });
  document.querySelectorAll('a[href^="#item-"]').forEach(link=>link.addEventListener('click',()=>{if(link.hash===location.hash)revealReportItem()}));
  window.addEventListener('scroll',requestTocDraw,{passive:true});window.addEventListener('resize',requestTocDraw);window.addEventListener('hashchange',()=>{revealReportItem();requestTocDraw()});applyFilters();revealReportItem();drawToc();
}
// Shared pagination state; server-rendered lists keep real navigation links.
const readPageState=()=>{
  const params=new URLSearchParams(location.search);
  const requested=Number(params.get('page')||1);
  return {page:Number.isSafeInteger(requested)?Math.max(0,requested-1):0,size:['10','20','30'].includes(params.get('per_page'))?Number(params.get('per_page')):10};
};
const writeListState=(values,hash)=>{
  const url=new URL(location.href);
  Object.entries(values).forEach(([key,value])=>{
    const isDefault=value===''||(key==='page'&&value===1)||(key==='per_page'&&value===10)||(key==='view'&&value==='compact');
    if(isDefault)url.searchParams.delete(key);else url.searchParams.set(key,value);
  });
  if(hash!==undefined)url.hash=hash;
  history.replaceState(null,'',`${url.pathname}${url.search}${url.hash}`);
};
const scrollList=element=>element?.scrollIntoView({block:'start',behavior:'instant'});
document.querySelectorAll('[data-pagination-server]').forEach(root=>{
  root.querySelector('[data-pagination-size]')?.addEventListener('change',event=>{
    const url=new URL(location.href);
    url.searchParams.set('per_page',event.target.value);
    url.searchParams.delete('page');
    url.hash=root.dataset.paginationAnchor||'';
    location.assign(url.href);
  });
});
document.querySelectorAll('[data-pager]').forEach(root=>{
  const items=[...root.querySelectorAll('[data-page-item]')],controls=root.querySelector('[data-page-controls]');
  if(!controls||!items.length)return;
  let {page,size}=readPageState();
  const status=controls.querySelector('[data-page-status]'),prev=controls.querySelector('[data-page-prev]'),next=controls.querySelector('[data-page-next]'),select=controls.querySelector('[data-page-size]');
  select.value=String(size);
  const draw=()=>{
    const pages=Math.max(1,Math.ceil(items.length/size));page=Math.max(0,Math.min(page,pages-1));
    items.forEach((item,i)=>item.hidden=i<page*size||i>=(page+1)*size);
    status.textContent=`${page+1} / ${pages}`;prev.disabled=page===0;next.disabled=page===pages-1;
    writeListState({page:page+1,per_page:size});
  };
  const move=delta=>{page+=delta;draw();scrollList(root)};
  prev.addEventListener('click',()=>move(-1));next.addEventListener('click',()=>move(1));
  select.addEventListener('change',()=>{size=Number(select.value);page=0;draw();scrollList(root)});draw();
});
document.querySelectorAll('[data-conference-browser]').forEach(root=>{
  const items=[...root.querySelectorAll('[data-conference-item]')].sort((a,b)=>Number(a.dataset.order)-Number(b.dataset.order)),venue=root.querySelector('[data-conference-venue]'),year=root.querySelector('[data-conference-year]'),status=root.querySelector('[data-conference-status]'),empty=root.querySelector('[data-conference-empty]'),prev=root.querySelector('[data-conference-prev]'),next=root.querySelector('[data-conference-next]'),sizeSelect=root.querySelector('[data-conference-size]');
  if(!venue||!year||!prev||!next||!sizeSelect)return;
  const form=root.querySelector('[data-conference-search]'),query=root.querySelector('[data-conference-query]'),clear=root.querySelector('[data-conference-clear]'),reset=root.querySelector('[data-conference-reset]'),topicFilter=root.querySelector('[data-conference-topic-filter]'),topicLabel=root.querySelector('[data-conference-topic-label]');
  const list=root.querySelector('.paper-list'),filters=[...root.querySelectorAll('[data-conference-filter]')],sort=root.querySelector('[data-conference-sort]');
  const options=new Map([venue,year].map(select=>[select,[...select.options].map(option=>({value:option.value,label:option.textContent}))]));
  list.append(...items);
  const normalize=value=>value.normalize('NFKC').toLocaleLowerCase().replace(/\s+/g,' ').trim();
  const indexed=new Map(items.map(item=>[item,{text:normalize(item.textContent),topics:JSON.parse(item.dataset.topics||'[]')}]));
  let scope='all',topic='',page=0,size=10,selectedVenue='',selectedYear='',sortOrder='newest';
  const restore=()=>{
    const params=new URLSearchParams(location.search);
    scope=['curated','surveys'].includes(params.get('scope'))?params.get('scope'):'all';
    sortOrder=params.get('sort')==='oldest'?'oldest':'newest';
    if(sort)sort.value=sortOrder;
    const validValue=(select,key)=>options.get(select).some(option=>option.value===params.get(key))?params.get(key):'';
    selectedVenue=validValue(venue,'venue');selectedYear=validValue(year,'year');
    query.value=(params.get('q')||'').slice(0,120);
    topic=(params.get('topic')||'').slice(0,100);
    ({page,size}=readPageState());sizeSelect.value=String(size);
  };
  const inScope=item=>scope==='curated'?item.dataset.curated==='true':scope==='surveys'?['survey','monograph'].includes(item.dataset.publicationType):true;
  const matchesText=item=>{
    const data=indexed.get(item),words=normalize(query?.value||'').split(' ').filter(Boolean);
    return (!topic||data.topics.includes(topic))&&words.every(word=>data.text.includes(word));
  };
  const matches=item=>inScope(item)&&matchesText(item)&&(!selectedVenue||item.dataset.venue===selectedVenue)&&(!selectedYear||item.dataset.year===selectedYear);
  const ordered=()=>[...items].sort((a,b)=>(sortOrder==='oldest'?1:-1)*(Number(a.dataset.year)-Number(b.dataset.year))||Number(a.dataset.order)-Number(b.dataset.order));
  const syncFacets=()=>{
    const available=items.filter(item=>inScope(item)&&matchesText(item));
    if(!available.some(item=>item.dataset.venue===selectedVenue))selectedVenue='';
    if(!available.some(item=>item.dataset.year===selectedYear&&(!selectedVenue||item.dataset.venue===selectedVenue)))selectedYear='';
    [[venue,'venue',selectedVenue,'year',selectedYear],[year,'year',selectedYear,'venue',selectedVenue]].forEach(([select,key,value,otherKey,otherValue])=>{
      const candidates=available.filter(item=>!otherValue||item.dataset[otherKey]===otherValue),counts=new Map();
      candidates.forEach(item=>counts.set(item.dataset[key],(counts.get(item.dataset[key])||0)+1));
      // Remove unavailable options instead of leaving a native menu full of zeros.
      select.replaceChildren(...options.get(select).filter(option=>!option.value||counts.has(option.value)).map(option=>new Option(`${option.label}（${option.value?counts.get(option.value):candidates.length}）`,option.value)));
      select.value=value;
    });
  };
  const persist=(push=false,clearHash=false)=>{
    const url=new URL(location.href);
    const values={scope:scope==='all'?'':scope,venue:selectedVenue,year:selectedYear,q:query.value.trim(),topic,sort:sortOrder==='oldest'?sortOrder:'',page:page?String(page+1):'',per_page:size===10?'':String(size)};
    Object.entries(values).forEach(([key,value])=>{if(value)url.searchParams.set(key,value);else url.searchParams.delete(key)});
    if(clearHash)url.hash='';
    if(url.href!==location.href)history[push?'pushState':'replaceState'](null,'',`${url.pathname}${url.search}${url.hash}`);
  };
  const draw=()=>{
    filters.forEach(button=>button.setAttribute('aria-pressed',String(scope===button.dataset.conferenceFilter)));
    syncFacets();
    const sorted=ordered(),matching=sorted.filter(matches);
    list.append(...sorted);
    const pages=Math.max(1,Math.ceil(matching.length/size));page=Math.max(0,Math.min(page,pages-1));
    items.forEach(item=>item.hidden=true);matching.slice(page*size,(page+1)*size).forEach(item=>item.hidden=false);
    if(empty)empty.hidden=matching.length>0;
    status.textContent=`${page+1} / ${pages}`;prev.disabled=page===0;next.disabled=page===pages-1;
    if(clear)clear.hidden=!query.value;
    if(topicFilter)topicFilter.hidden=!topic;
    if(topicLabel)topicLabel.textContent=topic;
    if(reset)reset.hidden=!(selectedVenue||selectedYear||topic||query?.value);
    root.querySelectorAll('[data-paper-topic]').forEach(link=>{const active=link.dataset.paperTopic===topic;link.classList.toggle('active',active);if(active)link.setAttribute('aria-current','true');else link.removeAttribute('aria-current')});
  };
  const changed=(push=true)=>{page=0;draw();persist(push,true)};
  venue.addEventListener('change',()=>{selectedVenue=venue.value;changed()});
  year.addEventListener('change',()=>{selectedYear=year.value;changed()});
  sort?.addEventListener('change',()=>{sortOrder=sort.value;changed()});
  filters.forEach(button=>button.addEventListener('click',()=>{scope=scope===button.dataset.conferenceFilter?'all':button.dataset.conferenceFilter;changed()}));
  form?.addEventListener('submit',event=>{event.preventDefault();changed()});
  query?.addEventListener('input',()=>changed(false));
  clear?.addEventListener('click',()=>{query.value='';changed();query.focus()});
  reset?.addEventListener('click',()=>{selectedVenue='';selectedYear='';topic='';if(query)query.value='';changed()});
  root.querySelector('[data-conference-topic-clear]')?.addEventListener('click',()=>{topic='';changed()});
  root.querySelectorAll('[data-paper-topic]').forEach(link=>link.addEventListener('click',event=>{
    if(event.metaKey||event.ctrlKey||event.shiftKey||event.altKey||event.button!==0)return;
    event.preventDefault();topic=link.dataset.paperTopic;scope='all';changed();scrollList(root);
  }));
  sizeSelect.addEventListener('change',()=>{size=Number(sizeSelect.value);changed();scrollList(root.querySelector('.paper-list'))});
  const move=delta=>{page+=delta;draw();persist(true,true);scrollList(list)};
  const revealPaper=()=>{
    const target=items.find(item=>`#${item.id}`===location.hash);
    if(!target)return false;
    if(!inScope(target))scope='all';
    if(!matches(target)){selectedVenue='';selectedYear='';topic='';if(query)query.value=''}
    page=Math.floor(ordered().filter(matches).indexOf(target)/size);draw();persist();
    requestAnimationFrame(()=>scrollList(target));return true;
  };
  window.addEventListener('hashchange',revealPaper);
  window.addEventListener('popstate',()=>{restore();if(!revealPaper()){draw();persist()}});
  prev.addEventListener('click',()=>move(-1));next.addEventListener('click',()=>move(1));
  restore();if(!revealPaper()){draw();persist()}
  root.querySelector('[data-conference-enhanced]').hidden=false;
  root.querySelector('[data-conference-controls]').hidden=false;
});
document.querySelectorAll('[data-version-browser]').forEach(root=>{
  const items=[...root.querySelectorAll('[data-version-item]')],groups=[...root.querySelectorAll('[data-version-group]')],project=root.querySelector('[data-version-project]'),year=root.querySelector('[data-version-year]'),sizeSelect=root.querySelector('[data-version-size]'),prev=root.querySelector('[data-version-prev]'),next=root.querySelector('[data-version-next]'),status=root.querySelector('[data-version-status]'),controls=root.querySelector('[data-version-controls]'),viewButtons=[...root.querySelectorAll('[data-version-view]')];
  const topic=root.querySelector('[data-version-topic]');
  const params=new URLSearchParams(location.search);
  const defaultProject=root.dataset.defaultProject||'qemu';
  let {page,size}=readPageState(),view=params.get('view')==='detailed'?'detailed':'compact';
  project.value=defaultProject;
  [['project',project],['year',year],['topic',topic]].forEach(([key,select])=>{const value=key==='project'&&params.get(key)==='all'?'':params.get(key);if([...select.options].some(option=>option.value===value))select.value=value});
  sizeSelect.value=String(size);
  const expandYears=()=>groups.forEach(group=>group.querySelector('[data-version-disclosure]').open=true);
  groups.forEach(group=>group.querySelector('summary').addEventListener('click',event=>{if(view==='detailed')event.preventDefault()}));
  const topicOptions=[...topic.options].filter(option=>option.value).map(option=>({
    option,label:option.textContent,items:items.filter(item=>item.dataset.topics.split(',').includes(option.value))
  }));
  const matchesTopic=item=>!topic.value||(item.dataset.topics||'').split(',').includes(topic.value);
  const matchesScope=item=>(!project.value||item.dataset.project===project.value)&&matchesTopic(item);
  // Derive years from all matching records, independently of pagination and
  // the selected year. Remove unavailable options instead of only hiding them.
  const syncYears=()=>{
    const selected=year.value;
    const values=['',...[...new Set(items.filter(matchesScope).map(item=>item.dataset.year))].sort().reverse()];
    if(values.length!==year.options.length||values.some((value,index)=>year.options[index].value!==value)){
      year.replaceChildren(...values.map(value=>new Option(value||'全部年份',value)));
    }
    year.value=values.includes(selected)?selected:'';
  };
  const matchingItems=()=>items.filter(item=>matchesScope(item)&&(!year.value||item.dataset.year===year.value));
  const draw=(hash)=>{
    const protocolOnly=project.value==='virtio';
    let available=false;
    for(const {option,label,items} of topicOptions){
      const count=items.filter(item=>!project.value||item.dataset.project===project.value).length;
      option.disabled=option.hidden=!count;
      option.textContent=count?`${label} · ${count}`:label;
      if(count)available=true;
    }
    if(protocolOnly||topic.selectedOptions[0]?.disabled)topic.value='';
    topic.closest('label').hidden=protocolOnly||!available;
    root.toggleAttribute('data-topic-active',!!topic.value);
    root.querySelectorAll('[data-note-topics]').forEach(note=>{
      note.hidden=!!topic.value&&!note.dataset.noteTopics.split(',').includes(topic.value);
    });
    syncYears();
    const matching=matchingItems(),pages=Math.max(1,Math.ceil(matching.length/size));
    const specificationCount=matching.filter(item=>item.dataset.kind==='specification').length;
    page=view==='compact'?0:Math.max(0,Math.min(page,pages-1));
    const visible=new Set(view==='compact'?matching:matching.slice(page*size,(page+1)*size));
    items.forEach(item=>item.hidden=!visible.has(item));
    groups.forEach(group=>{
      const children=[...group.querySelectorAll('[data-version-item]')];
      group.hidden=!children.some(item=>visible.has(item));
      group.querySelector('[data-version-year-count]').textContent=`${children.filter(item=>matching.includes(item)).length} ${protocolOnly?'份规范文档':'个版本'}`;
      const disclosure=group.querySelector('[data-version-disclosure]'),summary=disclosure.querySelector('summary');
      if(view==='detailed'){disclosure.open=true;summary.tabIndex=-1;summary.setAttribute('aria-disabled','true')}
      else{summary.removeAttribute('tabindex');summary.removeAttribute('aria-disabled')}
    });
    root.dataset.view=view;viewButtons.forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.versionView===view)));
    controls.hidden=view==='compact'||!matching.length;
    root.querySelector('[data-version-count]').textContent=protocolOnly?`${matching.length} 份规范文档`:
      specificationCount?`${matching.length-specificationCount} 个功能版本 · ${specificationCount} 份规范文档`:`${matching.length} 个功能版本`;
    root.querySelector('[data-version-empty]').hidden=matching.length>0;
    root.querySelectorAll('[data-version-topic-description]').forEach(note=>note.hidden=note.dataset.versionTopicDescription!==topic.value);
    const specNote=root.querySelector('[data-version-spec-note]');
    if(specNote)specNote.hidden=!protocolOnly&&!specificationCount;
    const softwareSources=document.querySelector('[data-version-software-sources]');
    if(softwareSources)softwareSources.hidden=protocolOnly;
    root.querySelector('[data-version-help]').textContent=protocolOnly
      ?'按文档日期列出规范阶段；草案单独标注。详细视图展示各版核心要点。'
      :specificationCount?'软件版本与协议规范按日期排列，规范阶段单独标注。'
      :topic.value?'仅显示与所选主题相关的发布要点。切换到“全部主题”可查看完整列表。'
      :view==='compact'?'精简显示所选范围内全部功能版本；切换详细视图可查看发布要点与相关统计。':'详细显示发布要点与相关统计，每页按功能版本计数。';
    status.textContent=`${page+1} / ${pages}`;prev.disabled=page===0;next.disabled=page===pages-1;
    writeListState({project:project.value===defaultProject?'':(project.value||'all'),year:year.value,topic:topic.value,view,page:page+1,per_page:size},hash);
  };
  [project,year,topic].forEach(select=>select.addEventListener('change',()=>{page=0;expandYears();draw('')}));
  viewButtons.forEach(button=>button.addEventListener('click',()=>{view=button.dataset.versionView;page=0;expandYears();draw('')}));
  sizeSelect.addEventListener('change',()=>{size=Number(sizeSelect.value);page=0;draw('');scrollList(root.querySelector('.version-controls'))});
  const move=delta=>{page+=delta;draw('');scrollList(root.querySelector('.version-controls'))};
  prev.addEventListener('click',()=>move(-1));next.addEventListener('click',()=>move(1));
  const revealHash=()=>{
    let id;try{id=decodeURIComponent(location.hash.slice(1))}catch{return}
    const target=document.getElementById(id);if(!target||!root.contains(target))return;
    if(id==='virtio-specifications'){
      project.value='virtio';year.value='';topic.value='';page=0;expandYears();draw();
      requestAnimationFrame(()=>scrollList(root.querySelector('.version-controls')));return;
    }
    let entry=target.closest('[data-version-item]');
    if(!entry&&target.matches('[data-version-group]'))entry=[...target.querySelectorAll('[data-version-item]')].find(item=>(!project.value||item.dataset.project===project.value)&&matchesTopic(item))||target.querySelector('[data-version-item]');
    if(!entry)return;
    if(entry.dataset.project==='virtio')project.value='virtio';
    else if(project.value&&project.value!==entry.dataset.project)project.value='';
    if(year.value&&year.value!==entry.dataset.year)year.value='';
    if(!matchesTopic(entry))topic.value='';
    entry.closest('[data-version-disclosure]').open=true;
    page=Math.floor(matchingItems().indexOf(entry)/size);draw();
    requestAnimationFrame(()=>scrollList(target));
  };
  document.querySelectorAll('[data-version-jump]').forEach(link=>link.addEventListener('click',event=>{
    event.preventDefault();const entry=document.getElementById(link.hash.slice(1));
    if(entry?.dataset.project)project.value=entry.dataset.project;
    writeListState({},link.hash);revealHash();
  }));
  document.querySelectorAll('[data-version-project-link]').forEach(link=>link.addEventListener('click',event=>{
    const value=link.dataset.versionProjectLink;
    if(![...project.options].some(option=>option.value===value))return;
    event.preventDefault();project.value=value;year.value='';topic.value='';page=0;expandYears();draw('version-list');
    scrollList(root.querySelector('.version-controls'));
  }));
  window.addEventListener('hashchange',revealHash);draw();if(location.hash)revealHash();
});
const topicDrawers=new Map();
document.querySelectorAll('[data-topic-group]').forEach(root=>{
  const toggle=root.querySelector('[data-topic-group-toggle]'),content=root.querySelector('[data-topic-group-content]');if(!toggle||!content)return;
  const draw=expanded=>{toggle.setAttribute('aria-expanded',String(expanded));toggle.title=`${expanded?'收起':'展开'}${toggle.textContent.trim()}`;content.hidden=!expanded;root.classList.toggle('is-collapsed',!expanded)};
  topicDrawers.set(root.id,draw);toggle.addEventListener('click',()=>draw(toggle.getAttribute('aria-expanded')!=='true'));draw(toggle.getAttribute('aria-expanded')==='true');
});
const expandTopicHash=hash=>{const draw=topicDrawers.get(hash.replace(/^#/,''));if(draw)draw(true)};
document.querySelectorAll('[data-topic-nav] a[href^="#"]').forEach(link=>link.addEventListener('click',()=>expandTopicHash(link.hash)));
window.addEventListener('hashchange',()=>expandTopicHash(window.location.hash));expandTopicHash(window.location.hash);
const backToTop=document.querySelector('[data-back-to-top]');
if(backToTop){
  // Keep the jump button out of the reading column on narrow report pages.
  const mobileTools=siteHeader?.querySelector('.mobile-head-tools');
  if(mobileTools&&document.querySelector('.report-layout,.archive-page,.home-grid')){
    const compact=window.matchMedia('(max-width:860px)');
    const placeButton=()=>{
      if(compact.matches)mobileTools.prepend(backToTop);
      else document.body.append(backToTop);
    };
    compact.addEventListener('change',placeButton);
    placeButton();
  }
  let backToTopFrame=0;const siteFooter=document.querySelector('.site-foot');
  const drawBackToTop=()=>{let footerOverlap=0;if(siteFooter){const footerRect=siteFooter.getBoundingClientRect();footerOverlap=Math.max(0,Math.min(footerRect.height,window.innerHeight-footerRect.top))}backToTop.style.setProperty('--footer-offset',`${Math.round(footerOverlap)}px`);const scrollRange=Math.max(0,document.documentElement.scrollHeight-window.innerHeight);const longPage=scrollRange>0;const revealAt=Math.min(Math.max(480,window.innerHeight*.75),scrollRange*.6);const pastThreshold=window.scrollY>revealAt;backToTop.classList.toggle('is-visible',longPage&&pastThreshold);backToTopFrame=0};
  const requestBackToTopDraw=()=>{if(!backToTopFrame)backToTopFrame=window.requestAnimationFrame(drawBackToTop)};
  backToTop.addEventListener('click',()=>window.scrollTo({top:0,behavior:window.matchMedia('(prefers-reduced-motion:reduce)').matches?'auto':'smooth'}));
  window.addEventListener('scroll',requestBackToTopDraw,{passive:true});window.addEventListener('resize',requestBackToTopDraw);if('ResizeObserver'in window)new ResizeObserver(requestBackToTopDraw).observe(document.body);drawBackToTop();
}
