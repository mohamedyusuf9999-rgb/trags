import { createRoot } from 'react-dom/client';
import App from './App';
import './styles.css';

const container = document.getElementById('root');
if (!container) {
  throw new Error('Root element not found');
}
// No StrictMode: the ProseMirror editor manages an imperative EditorView and
// should not be mounted/unmounted twice in development.
createRoot(container).render(<App />);
