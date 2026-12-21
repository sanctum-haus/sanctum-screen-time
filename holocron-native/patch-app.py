"""Patch the Holocron app to add Screen Time tab."""
import sys

# ── Patch App.tsx ──
app_path = sys.argv[1] + '/src/renderer/App.tsx'
content = open(app_path).read()

# 1. Add import for Clock/Moon icon and ScreenTimePanel
old_import = "import { Zap, Database, Palette, MessageSquare, Shield, Activity, Send, BookOpen } from 'lucide-react'"
new_import = "import { Zap, Database, Palette, MessageSquare, Shield, Activity, Send, BookOpen, Moon } from 'lucide-react'\nimport { ScreenTimePanel } from './components/ScreenTimePanel'"
content = content.replace(old_import, new_import)

# 2. Add Screen Time nav icon after Library
old_nav = """<NavIcon icon={<BookOpen />} active={activeTab === 'library'} onClick={() => setActiveTab('library')} testId="nav-library" />"""
new_nav = """<NavIcon icon={<BookOpen />} active={activeTab === 'library'} onClick={() => setActiveTab('library')} testId="nav-library" />
        <NavIcon icon={<Moon />} active={activeTab === 'screentime'} onClick={() => setActiveTab('screentime')} testId="nav-screentime" />"""
content = content.replace(old_nav, new_nav)

# 3. Add Screen Time panel in AnimatePresence (before the service panels)
old_service = """          {(activeTab === 'command' || activeTab === 'health' || activeTab === 'library') && ("""
new_service = """          {activeTab === 'screentime' && (
            <motion.div key="screentime" initial={{ opacity: 0, scale: 0.98 }} animate={{ opacity: 1, scale: 1 }} exit={{ opacity: 0 }}>
              <ScreenTimePanel />
            </motion.div>
          )}

          {(activeTab === 'command' || activeTab === 'health' || activeTab === 'library') && ("""
content = content.replace(old_service, new_service)

open(app_path, 'w').write(content)
print(f'Patched {app_path}')

# ── No preload/main changes needed — direct fetch works on localhost ──
print('Note: ScreenTimePanel uses direct fetch to localhost:4077 (no IPC needed)')
