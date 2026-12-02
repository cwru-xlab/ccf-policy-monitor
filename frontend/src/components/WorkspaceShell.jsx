import { NavLink } from 'react-router-dom'

const navigation = [
  { label: 'Home', path: '/dashboard', end: true },
  { label: 'Policy Database', path: '/policies' },
  { label: 'Document Mappings', path: '/mappings' },
  // Hidden from the sidebar
  // { label: 'Guideline Database', path: '/guidelines' },
  { label: 'Review Sessions', path: '/reviews' },
  { label: 'Audit Log', path: '/audit-log' },
]

export default function WorkspaceShell({
  pageClassName = '',
  helpLabel,
  onHelp,
  children,
}) {
  const pageClass = ['app-page', 'ccf-dashboard', pageClassName]
    .filter(Boolean)
    .join(' ')

  return (
    <div className={pageClass}>
      <header className="top-bar">
        <div className="brand-area">
          <span className="brand-name">CCF</span>
          <span className="brand-divider" />
          <span className="workspace-name">
            Insurance Policy Review Workspace
          </span>
        </div>

        <div className="top-right">
          {onHelp && (
            <button
              type="button"
              className="ccf-help-button"
              aria-label={helpLabel || 'Help'}
              title={helpLabel || 'Help'}
              onClick={onHelp}
            >
              ?
            </button>
          )}

          <div className="user-area">
            <div className="user-avatar">SC</div>
            <span>Sarah Chen</span>
          </div>
        </div>
      </header>

      <div className="app-body">
        <aside className="sidebar" aria-label="Main navigation">
          {navigation.map((item) => (
            <NavLink
              key={item.path}
              to={item.path}
              end={item.end}
              className={({ isActive }) =>
                `nav-item${isActive ? ' active' : ''}`
              }
            >
              {item.label}
            </NavLink>
          ))}
        </aside>

        {children}
      </div>
    </div>
  )
}
