export function openLibraryDraft(manifest) {
  const config = manifest.config;
  const groupNames = [...new Set(config.agents.flatMap(agent => agent.groups))];
  const groups = groupNames.map((name, i) => ({id: 'g' + i, name}));
  const groupId = name => groups.find(group => group.name === name).id;
  const agents = config.agents.map((agent, i) => ({
    ...agent, id: 'a' + i, groups: agent.groups.map(groupId)
  }));
  const channels = config.channels.map((channel, i) => ({
    ...channel, id: 'c' + i,
    everyone: channel.members.includes('*'),
    groups: channel.members.filter(name => groupNames.includes(name)).map(groupId),
    agentIds: agents.filter(a => channel.members.includes(a.name)).map(a => a.id)
  }));
  function card(task, id, label) {
    const eligible = task.eligible ?? ['*'];
    const selected = agents.filter(agent => eligible.includes('*') || eligible.includes(agent.name)
      || agent.groups.some(g => eligible.includes(groups.find(group => group.id === g).name)));
    return {id, ref:task.ref ?? id, label, title: task.title, instruction: task.instruction, eligible,
      agents: selected.map(agent => agent.id)};
  }
  const libraryTasks = config.tasks.map((task, i) => card(task, 'initial-' + i, '初始任务'));
  for (const event of config.events) {
    event.actions.forEach((action, i) => {
      if (action.type === 'task_create')
        libraryTasks.push(card(action, event.id + '-' + i, 'T + ' + event.trigger.seconds + 's'));
    });
  }
  return {title: manifest.title, description: manifest.description, briefing: config.briefing,
    worldDescription: config.world.description, groups, agents, channels, libraryTasks,
    tasks: structuredClone(libraryTasks), events: [], outputs: [], maxClaims: config.task_machine.max_claims_per_turn ?? 1,
    tables: Object.keys(config.world.database.tables).join(', '), preset: manifest};
}
