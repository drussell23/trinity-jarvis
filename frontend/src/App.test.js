import { render, screen } from '@testing-library/react';
import App from './App';

// The app's first screen, before any backend answers: the J.A.R.V.I.S. gate.
// (The create-react-app placeholder looked for a "learn react" link this app
// never had.)
test('renders the J.A.R.V.I.S. gate while it connects', () => {
  render(<App />);
  expect(screen.getByText('J.A.R.V.I.S.')).toBeInTheDocument();
  expect(screen.getByText(/connecting/i)).toBeInTheDocument();
});
