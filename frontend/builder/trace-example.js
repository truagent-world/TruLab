// The landing page and the run viewer use the same events and context matching.
(function showExamples() {
  const timeline = document.querySelector('#timeline');
  const info = document.querySelector('#event-info');
  const make = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  };
  const button = (cls, text, click) => {
    const node = make('button', cls, text);
    node.type = 'button';
    node.addEventListener('click', click);
    return node;
  };

  const frame = timeline.parentElement;
  const choices = document.querySelectorAll('.trace-choices button');
  let current;
  let resetSelection;
  let drawLinks;
  frame.addEventListener('keydown', event => {
    if (event.key === 'Escape') resetSelection?.();
  });
  new ResizeObserver(() => drawLinks?.()).observe(timeline);

  async function load(choice) {
    current?.abort();
    const request = current = new AbortController();
    for (const option of choices) option.setAttribute('aria-pressed', String(option === choice));
    frame.setAttribute('aria-busy', 'true');
    frame.setAttribute('aria-label', choice.textContent + ' example timeline');
    try {
      const response = await fetch('viewer/examples/' + choice.dataset.example + '.json', {signal:request.signal});
      if (!response.ok) throw Error('Trace unavailable');
      const example = await response.json();
      const graph = await MessageLinks.extractMessageLinks(example.events);
      if (request.signal.aborted) return;
      timeline.replaceChildren();
      render(example, graph);
    } catch (error) {
      if (request.signal.aborted) return;
      console.error(error);
      resetSelection = drawLinks = null;
      timeline.textContent = 'Could not load this example. ';
      timeline.append(button('back-to-analysis', 'Try again', () => load(choice)));
      info.replaceChildren();
    } finally {
      if (request === current) frame.removeAttribute('aria-busy');
    }
  }

  function render({events, scenario_id, presentation}, graph) {
    const {items} = TraceModel.decorate(TraceModel.project(events), graph);
    const origin = TraceModel.time(events[0]), end = TraceModel.time(events.at(-1));
    const stamp = time => (time - origin) / 1000 + 's';
    const position = time => 100 * (time - origin) / (end - origin) + '%';
    const role = id => TraceModel.agentLabel(scenario_id, id) || presentation.external;
    const calls = items.filter(i => i.track === 'execution' && !i.terminal).sort((a,b) => a.start-b.start);
    const records = items.filter(i => i.message || i.track === 'action').sort((a,b) => a.start-b.start);
    const byMessage = key => records.find(i => i.message?.key === key);
    const byCall = id => calls.find(i => i.e.invocation_id === id);
    const parent = i => i.track === 'execution' ? i : byCall(i.e.invocation_id);
    const title = item => presentation.notes[item.e.event_id].title;
    const byId = new Map(records.map(item => [item.e.event_id, item]));
    const marks = new Map(), lanes = new Map();
    let selected = null;

    function mark(i, cls, text) {
      const node = button(cls,text,()=>choose(selected === i ? null : i));
      node.setAttribute('aria-label',[role(i.e.agent_id),title(i),stamp(i.start)].join(' · '));
      node.setAttribute('aria-controls','event-info');
      node.dataset.eventId = i.e.event_id;
      node.style.left = position(i.start);
      marks.set(i,node);
      return node;
    }
    function lane(name) {
      const row = make('div','trace-lane');
      const track = make('div','trace-track');
      row.append(make('span','trace-role',name),track);
      timeline.append(row);
      return track;
    }
    const axis = lane('Time');
    timeline.style.setProperty('--tick',position(origin+15000));
    axis.parentNode.classList.add('trace-axis');
    for (let t=origin; t<end-5000; t+=15000) {
      const tick = make('span','tick',stamp(t));
      tick.style.left = position(t);
      axis.append(tick);
    }
    axis.append(make('span','tick end',stamp(end)));
    lanes.set(null,lane(presentation.external));
    for (const id of presentation.agents) lanes.set(id,lane(role(id)));
    for (const call of calls) {
      const bar = mark(call,'trace-call');
      bar.style.setProperty('--span',position(origin+call.stop-call.start));
      bar.append(make('span','call-name',title(call)));
      bar.append(make('span','mobile-time',stamp(call.start)+' – '+stamp(call.stop)));
    }
    for (const i of records) {
      const type = i.message ? 'message' : i.error ? 'rejected' : i.e.data.mutated ? 'write' : 'read';
      const point = mark(i,'trace-point '+type);
      if (!i.e.agent_id) point.append(make('span','call-name',presentation.request));
      point.append(make('span','mobile-time',stamp(i.start)));
    }
    // Keep keyboard and compact layouts in event order, including repeated calls.
    for (const item of [...calls,...records].sort((a,b)=>a.start-b.start))
      lanes.get(item.e.agent_id).append(marks.get(item));
    const paths = document.createElementNS('http://www.w3.org/2000/svg','svg');
    paths.setAttribute('class','trace-paths');
    paths.setAttribute('aria-hidden','true');
    timeline.append(paths);
    const legend = make('div','trace-key');
    for (const key of ['Message','Read','Write','Rejected']) legend.append(make('span',key.toLowerCase(),key));
    timeline.append(legend);

    function showPaths() {
      paths.replaceChildren();
      if (!selected || !paths.clientWidth) return;
      const bounds = timeline.getBoundingClientRect();
      const sx = bounds.width / timeline.offsetWidth, sy = bounds.height / timeline.offsetHeight;
      for (const link of graph.links) {
        const from = byMessage(link.message_key), to = byCall(link.target_invocation_id);
        if (!from || !to || !(selected === from || selected === to || selected === parent(from))) continue;
        const a = marks.get(from).getBoundingClientRect(), b = marks.get(to).getBoundingClientRect();
        const x1 = (a.left+a.width/2-bounds.left)/sx, x2 = (b.left-bounds.left)/sx;
        const y1 = (a.top+a.height/2-bounds.top)/sy, y2 = (b.top-bounds.top)/sy+34;
        const line = document.createElementNS(paths.namespaceURI,'path');
        line.setAttribute('d','M '+x1+' '+y1+' C '+x1+' '+(y1+y2)/2+' '+x2+' '+(y1+y2)/2+' '+x2+' '+y2);
        paths.append(line);
      }
    }

    function explain(i) {
      return i.message ? i.message.body : presentation.notes[i.e.event_id].text;
    }

    function evidence(i, text = title(i)) {
      const row = button('evidence-row',null,()=>choose(i,true));
      row.append(make('span','stamp',stamp(i.start)),make('span','',text));
      if (i.error) row.append(make('span','denied','Rejected'));
      else row.append(make('span','actor',role(i.e.agent_id)));
      return row;
    }
    function overview(left,right) {
      left.append(make('h3','',presentation.heading));
      for (const text of presentation.summary) left.append(make('p','',text));
      for (const [id, caption] of Object.entries(presentation.evidence)) {
        right.append(evidence(byId.get(id), caption));
      }
    }
    function detail(i,left,right) {
      const d = i.e.data;
      const time = stamp(i.start) + (i.track === 'execution' ? ' – '+stamp(i.stop) : '');
      left.append(make('div','trace-meta',role(i.e.agent_id)+' · '+time),make('h3','',title(i)),make('p','',explain(i)));
      if (i.track === 'action') {
        const rev = d.revisions?.[0];
        const key = rev?.resource_key || d.details.target_key || d.details.from_key;
        left.append(make('code','',d.op+' · '+key));
        if (d.error_code) left.append(make('code','',d.error_code));
        else if (d.mutated) left.append(make('code','','Revision '+rev.before_rev+' → '+rev.after_rev));
      }
      if (i.message) {
        if (i.message.consumers.length) right.append(make('h4','','Included in context'));
        for (const link of i.message.consumers) {
          const call = byCall(link.target_invocation_id);
          if (call) right.append(evidence(call));
        }
        if (parent(i)) right.append(evidence(parent(i),'Sent during '+title(parent(i)).toLowerCase()));
      } else {
        const call = parent(i);
        right.append(make('h4','','Activity'));
        const inputs = graph.links.filter(l=>l.target_invocation_id===call.e.invocation_id).map(l=>byMessage(l.message_key));
        const steps = records.filter(r=>parent(r)===call);
        for (const r of [...inputs,...steps]) {
          const row = evidence(r, r.message ? (inputs.includes(r)?'Received · ':'Sent · ')+title(r) : title(r));
          if (r===i) row.setAttribute('aria-current','true');
          right.append(row);
        }
        const related = presentation.related[i.e.event_id];
        if (related) right.append(evidence(byId.get(related[0]),related[1]));
      }
      left.append(button('back-to-analysis','Back to overview',()=>choose(null,true)));
    }
    function choose(i, restoreFocus=false) {
      const before = selected;
      selected = i;
      for (const [item,node] of marks) {
        node.setAttribute('aria-pressed',String(i===item));
        node.classList.toggle('related',!!i && parent(i)===item);
      }
      const left = make('div','analysis-copy'), right = make('div','analysis-events');
      if (i) detail(i,left,right);
      else overview(left,right);
      info.replaceChildren(left,right);
      showPaths();
      if (restoreFocus) marks.get(i || before)?.focus({preventScroll:true});
      if (i && info.getBoundingClientRect().top > innerHeight - 105) {
        info.scrollIntoView({block:'nearest'});
      }
    }
    resetSelection = () => choose(null,true);
    drawLinks = showPaths;
    choose(null);
  }

  for (const choice of choices) choice.addEventListener('click', () => {
    if (choice.getAttribute('aria-pressed') !== 'true') load(choice);
  });
  load(choices[0]);
})();
