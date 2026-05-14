import { Link, Route, Routes } from "react-router-dom";
import Home from "./pages/Home";
import Verify from "./pages/Verify";

export default function App() {
  return (
    <div className="app">
      <header className="app-header">
        <Link to="/" className="brand">
          <span className="brand-mark">L</span>
          <span className="brand-name">
            Lang<strong>Ledger</strong>
          </span>
          <span className="brand-tag">Auditor Portal</span>
        </Link>
        <nav className="app-nav">
          <a
            href="https://github.com/CrimsonSithria/langledger-v2"
            target="_blank"
            rel="noreferrer"
          >
            GitHub
          </a>
        </nav>
      </header>
      <main>
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/verify/:eventId" element={<Verify />} />
          <Route
            path="*"
            element={
              <section className="container">
                <h1>Not found</h1>
                <p>
                  <Link to="/">Back to home</Link>
                </p>
              </section>
            }
          />
        </Routes>
      </main>
      <footer className="app-footer">
        <p>
          LangLedger is open source.{" "}
          <a
            href="https://github.com/CrimsonSithria/langledger-v2"
            target="_blank"
            rel="noreferrer"
          >
            View source &amp; recompute proofs locally
          </a>
          .
        </p>
      </footer>
    </div>
  );
}
