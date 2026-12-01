/**
 * Collapsible side drawer.
 */

import { el, state } from './state.js';

// ==========================================================================
// Drawer (Volet latéral) Management
// ==========================================================================
export function initDrawer() {
  const isMobile = window.innerWidth <= 768;
  const savedState = localStorage.getItem('chassitant_drawer_collapsed');

  if (isMobile) {
    state.drawerOpen = false;
  } else {
    state.drawerOpen = savedState !== 'true';
  }
  updateDrawerState();

  el.btnHamburger.addEventListener('click', toggleDrawer);
  if (el.btnCloseDrawer) {
    el.btnCloseDrawer.addEventListener('click', closeDrawer);
  }
  el.drawerBackdrop.addEventListener('click', closeDrawer);

  // Touch swipe left to close drawer on mobile
  let touchStartX = 0;
  let touchStartY = 0;
  el.drawer.addEventListener('touchstart', (e) => {
    if (e.touches && e.touches[0]) {
      touchStartX = e.touches[0].clientX;
      touchStartY = e.touches[0].clientY;
    }
  }, { passive: true });

  el.drawer.addEventListener('touchend', (e) => {
    if (e.changedTouches && e.changedTouches[0]) {
      const touchEndX = e.changedTouches[0].clientX;
      const touchEndY = e.changedTouches[0].clientY;
      const diffX = touchEndX - touchStartX;
      const diffY = touchEndY - touchStartY;
      // If swiped left by at least 50px with low vertical movement
      if (diffX < -50 && Math.abs(diffY) < 100) {
        closeDrawer();
      }
    }
  }, { passive: true });

  window.addEventListener('resize', () => {
    const mobileNow = window.innerWidth <= 768;
    if (!mobileNow && el.drawerBackdrop.classList.contains('active')) {
      closeDrawer();
    }
  });
}

export function updateDrawerState() {
  const isMobile = window.innerWidth <= 768;
  if (isMobile) {
    if (state.drawerOpen) {
      el.drawer.classList.add('open');
      el.drawer.classList.remove('collapsed');
      el.drawerBackdrop.classList.add('active');
    } else {
      el.drawer.classList.remove('open');
      el.drawer.classList.add('collapsed');
      el.drawerBackdrop.classList.remove('active');
    }
  } else {
    el.drawer.classList.remove('open');
    el.drawerBackdrop.classList.remove('active');
    if (state.drawerOpen) {
      el.drawer.classList.remove('collapsed');
    } else {
      el.drawer.classList.add('collapsed');
    }
  }
}

export function toggleDrawer() {
  state.drawerOpen = !state.drawerOpen;
  const isMobile = window.innerWidth <= 768;
  if (!isMobile) {
    localStorage.setItem('chassitant_drawer_collapsed', state.drawerOpen ? 'false' : 'true');
  }
  updateDrawerState();
}

export function closeDrawer() {
  state.drawerOpen = false;
  const isMobile = window.innerWidth <= 768;
  if (!isMobile) {
    localStorage.setItem('chassitant_drawer_collapsed', 'true');
  }
  updateDrawerState();
}
