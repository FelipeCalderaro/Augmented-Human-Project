import { Component, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import Avatar from "./Avatar";
import Settings from "./Settings";
import Console from "./Console";
import "./inkwright.css";
import "./styles.css";

/** A render error shows what broke and a way back, instead of an empty (black) window. */
class Boundary extends Component<{ children: ReactNode }, { error?: Error }> {
  state: { error?: Error } = {};
  static getDerivedStateFromError(error: Error) { return { error }; }
  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="iw-root crash">
        <p className="iw-eyebrow">[ERR] the interface hit an error</p>
        <pre className="iw-console">{String(this.state.error.stack ?? this.state.error)}</pre>
        <button className="iw-btn" onClick={() => location.reload()}>Reload window</button>
      </div>
    );
  }
}

// One bundle, three windows: the shell opens index.html#avatar, #settings and #console.
const view = location.hash.slice(1);
document.body.className = view === "settings" ? "settings-body" : view === "console" ? "console-body" : "avatar-body";
createRoot(document.getElementById("root")!).render(
  <Boundary>{view === "settings" ? <Settings /> : view === "console" ? <Console /> : <Avatar />}</Boundary>);
