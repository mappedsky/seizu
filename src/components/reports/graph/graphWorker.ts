import { arrange, type ArrangeRequest } from './graphArrange';

// Told apart from the page's own `message` events by running only as a worker:
// nothing else imports this module.
addEventListener('message', (event: MessageEvent<ArrangeRequest>) => {
  postMessage(arrange(event.data));
});
