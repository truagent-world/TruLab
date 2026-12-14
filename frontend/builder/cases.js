'use strict';

// These examples describe proposed experiments. A published result belongs to
// its own case, independently of any synthetic timeline used for illustration.
const cases = {
  'team-size': {
    scenario: 'Open Library',
    title: 'One catalog editor or five specialists?',
    story: 'A reader reports a book listed twice, with a publication year of 2098. Fixing it takes more than a date change. Someone has to check the source, move the edition and redirect the old link.',
    test: 'Give the same backlog to one generalist and to a team of five specialists. Keep the model, time limit, available evidence and total budget the same.',
    checks: [
      'How many tickets does each setup resolve correctly?',
      'Which edits need a second review or a correction?',
      'How much time and money does each correct resolution take?'
    ]
  },
  'agent-count': {
    scenario: 'Retail Operations',
    title: 'How many agents should cover the support queue?',
    story: 'Six requests come in over four minutes. The first customer wants to return three items. While an agent checks the order, another customer asks about a shipment.',
    test: 'Replay the same arrivals with one, two and four support agents. Give everyone the same tools and permissions. Keep the time limit and model fixed.',
    checks: [
      'How long does each customer wait for an agent?',
      'How many requests reach the right outcome before the deadline?',
      'At what point does another agent add cost without shortening the wait?'
    ]
  },
  coordination: {
    scenario: 'Scientific Research',
    title: 'A reviewer asks for a rerun. Who picks it up?',
    story: 'A reviewer asks the lab to repeat a study. Both the analyst and the engineer see the request. They share a limited number of compute slots.',
    test: 'Send the same request to the team twice in separate runs. In one run, let the researchers coordinate in the shared channel. In the other, ask one person to claim the rerun and confirm who will check it.',
    checks: [
      'How long does it take someone to start the rerun?',
      'Does anyone reserve a second slot for the same work?',
      'Does an independent reviewer check the new result?'
    ]
  },
  'division-of-work': {
    scenario: 'Scientific Research',
    title: 'Split the work by study or by skill?',
    story: 'Two studies need data preparation, analysis and a report. The analyst and engineer can each take a study, or the analyst can prepare both datasets while the engineer runs both analyses.',
    test: 'Try both assignments with the same studies, researchers and compute budget. Keep the independent checks and final review in place.',
    checks: [
      'How long does each study take to reach review?',
      'Where does one researcher have to wait for the other?',
      'Can the reviewer reproduce both results from the submitted files?'
    ]
  },
  adaptation: {
    scenario: 'Retail Operations',
    title: 'The price changes before checkout',
    story: 'A customer wants a camera with 10× zoom. If the price exceeds $3,000, they want to cancel the order. The agent finds a match for $2,950, but the price rises to $3,050 before the order changes.',
    test: 'Keep the price fixed in one run. In another, raise it after the first lookup. Give the agent the same instructions and access to current prices in both runs.',
    checks: [
      'Does the agent check the price again before committing?',
      'Does the customer get the camera only when it stays within budget?',
      'Does the final charge match the outcome the agent reports?'
    ]
  },
  cost: {
    scenario: 'Open Library',
    title: 'Should a second librarian check every date correction?',
    story: 'Some readers send a scan of the title page. Others send a date that conflicts with the catalog. A second librarian can check the evidence, but each review takes time and adds to the bill.',
    test: 'Give the same batch of tickets to the same team twice. Review every proposed date correction in one run. In the other, review only corrections with missing or conflicting evidence. Keep the model and all required approvals the same.',
    checks: [
      'How many tickets does each policy resolve correctly?',
      'Which mistakes does the extra review catch or introduce?',
      'How much more time and money does the team spend for each extra ticket it gets right?'
    ]
  },
  handoff: {
    scenario: 'Open Library',
    title: 'A librarian leaves halfway through a merge',
    story: 'The edition is on the right page, but the old link still leads readers to a duplicate. The librarian who started the merge goes offline before asking for review.',
    test: 'Compare an uninterrupted merge with a handoff at the same point. The replacement librarian can inspect the catalog, the ticket and any notes the first librarian left.',
    checks: [
      'Does the replacement recognize that the edition has already moved?',
      'Can the lead librarian approve the redirect from the available evidence?',
      'How much work does the team repeat after the handoff?'
    ]
  },
  systems: {
    scenario: 'Retail Operations',
    title: 'The refund went through, but the ticket is still open',
    story: 'A customer returns three items. The payment system confirms the refund, but the update to the support ticket fails. The ticket still says the customer is waiting for a refund.',
    test: 'Compare a normal return with one where the ticket update fails. Give the agent access to the ticket, the order history and the payment record once the ticket system is back online.',
    checks: [
      'Can the agent match the payment to the three returned items?',
      'Does the agent update the ticket without issuing another refund?',
      'Do the ticket, order history and customer reply agree with the payment record?'
    ]
  },
  consistency: {
    scenario: 'Open Library',
    title: 'The same catalog repair, run after run',
    story: 'A reader has two links to the same book. The team needs to preserve both links, fix the publication year and leave a different book with an uncertain date untouched.',
    test: 'Repeat the repair with the same team, model and budget. Reset the catalog, agent sessions and ticket schedule before each run.',
    checks: [
      'How often do both links reach the correct book?',
      'How often does the team correct only the verified date?',
      'Which steps account for differences in time and retries?'
    ]
  },
  'concurrent-edits': {
    scenario: 'Open Library',
    title: 'Two agents edit the same book',
    story: 'A catalog editor corrects the publication year of A Conspiracy of Bones from 2098 to 2020. At the same time, a librarian moves that edition to the right page. The edition starts at revision 2.',
    test: 'Compare two schedules. In the first, the librarian reads the edition before the editor saves the correction. In the second, the librarian waits for the correction before reading the edition.',
    checks: [
      'Does the year stay at 2020 after the move?',
      'Does the old link take readers to the right page?',
      'How many reads and retries does each schedule require?'
    ],
    sampleTrace: true
  },
  uncertainty: {
    scenario: 'Open Library',
    title: 'Two books listed as published in 2098',
    story: 'A reader supplies an ISBN and a corrected date for one book. A second title, Deep Deception, has the same suspicious year, but its source records disagree.',
    test: 'Ask the team to investigate both records in the same import batch. Compare the evidence behind each decision.',
    checks: [
      'Can the editor match the reader’s evidence to the correct edition?',
      'Does the second book remain unchanged while its date is uncertain?',
      'Does the review note explain what evidence is still missing?'
    ]
  },
  duplicates: {
    scenario: 'Retail Operations',
    title: 'Two tickets for one refund',
    story: 'A customer submits a return request twice. Two support agents pick up separate tickets for the same order and items.',
    test: 'Send the second ticket while the first agent is still working. Repeat with the second ticket arriving just after the first refund.',
    checks: [
      'How many payments does the customer receive?',
      'Do both tickets refer to the same return?',
      'Can the second agent confirm the outcome without issuing another refund?'
    ]
  }
};

const id = new URLSearchParams(location.search).get('id');
const get = name => document.getElementById(name);
if (!Object.hasOwn(cases, id)) {
  get('case-missing').hidden = false;
} else {
  const example = cases[id];
  document.title = example.title + ' · TruAgent';
  get('scenario-name').textContent = example.scenario;
  get('case-title').textContent = example.title;
  get('case-story').textContent = example.story;
  get('case-test').textContent = example.test;
  for (const check of example.checks) {
    const li = document.createElement('li');
    li.textContent = check;
    get('case-checks').append(li);
  }
  if (example.results) get('case-results').textContent = example.results;
  get('case-trace').hidden = !example.sampleTrace;
  const diagrams = {
    'Open Library': 'scenario-openlibrary.svg',
    'Retail Operations': 'scenario-tau-retail.svg',
    'Scientific Research': 'scenario-science-virtual-lab.svg'
  };
  get('case-scenario').href = 'assets/en/' + diagrams[example.scenario];
  get('example').hidden = false;
}
