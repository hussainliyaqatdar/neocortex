import { track } from '../analytics/track';

export function ChatButton() {
  return <button onClick={() => { track('chat_opened', { source: 'help_menu' }); openChat(); }}>Chat with us</button>;
}
