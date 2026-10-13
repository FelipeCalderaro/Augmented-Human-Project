import { Component, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import Avatar from "./Avatar";
import Settings from "./Settings";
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

// One bundle, two windows: the shell opens index.html#avatar and index.html#settings.
const settings = location.hash === "#settings";
document.body.className = settings ? "settings-body" : "avatar-body";
createRoot(document.getElementById("root")!).render(<Boundary>{settings ? <Settings /> : <Avatar />}</Boundary>);
