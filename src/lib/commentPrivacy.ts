import { useCallback, useEffect, useState } from 'react';

// Hide / show the comment text in the audience comments table (e.g. while sharing the screen), remembered in this browser only.
const STORAGE_KEY = 'sada.hideComments';
const CHANGE_EVENT = 'sada:hide-comments';

function readHidden(): boolean {
  try {
    return localStorage.getItem(STORAGE_KEY) === '1';
  } catch {
    return false; // storage blocked (private window): comments start visible, the switch still works for this page
  }
}

export function useHideComments(): [boolean, (hidden: boolean) => void] {
  const [hidden, setHiddenState] = useState(readHidden);

  useEffect(() => {
    const sync = () => setHiddenState(readHidden());
    window.addEventListener(CHANGE_EVENT, sync);
    window.addEventListener('storage', sync); // other tabs
    return () => {
      window.removeEventListener(CHANGE_EVENT, sync);
      window.removeEventListener('storage', sync);
    };
  }, []);

  const setHidden = useCallback((value: boolean) => {
    try {
      localStorage.setItem(STORAGE_KEY, value ? '1' : '0');
    } catch {
      // not persisted - still applied below
    }
    setHiddenState(value);
    window.dispatchEvent(new Event(CHANGE_EVENT));
  }, []);

  return [hidden, setHidden];
}
