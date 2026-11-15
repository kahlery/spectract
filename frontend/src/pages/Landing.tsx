const QUESTIONS = [
  ["Business fit", "Does it do what the business asked for, no more and no less?"],
  ["Technical soundness", "Do the tests pass when we run them, and would they notice a broken line?"],
  ["Anti-patterns", "Skipped tests, swallowed errors, values hard-coded to make a test pass?"],
  ["Long-term health", "Do the requirements that worked before still work?"],
];

export default function Landing() {
  return (
    <main className="landing stack" style={{ ["--gap" as string]: "40px" }}>
      <section className="hero">
        <img src="/icon.png" alt="Spectract" width={72} height={72} className="hero-icon" />
        <h1>Read what needs reading. Skip what has been proven.</h1>
        <p>
          A coding agent hands you a spec, a plan, code, tests and docs in one merge request. Spectract checks each piece and
          tells you which ones need your judgment and which ones are backed by evidence it reproduced itself.
        </p>
        <div className="row" style={{ marginTop: 28 }}>
          <a className="btn primary" href="#/mrs">
            Open merge requests
          </a>
          <a className="btn" href="#/eval">
            See the evaluation
          </a>
        </div>
      </section>

      <section className="stack-sm">
        <h2>Four questions per artifact</h2>
        <div className="qgrid">
          {QUESTIONS.map(([title, text]) => (
            <div className="card" key={title}>
              <h3>{title}</h3>
              <p className="soft">{text}</p>
            </div>
          ))}
        </div>
      </section>

      <section className="card stack-sm">
        <h2>The rule</h2>
        <div className="row" style={{ alignItems: "flex-start", gap: 16 }}>
          <span className="badge judge" style={{ minWidth: 64, justifyContent: "center" }}>Judge</span>
          <p className="soft" style={{ flex: 1 }}>
            Any check may raise a concern, including AI checks. A concern means a person looks at it.
          </p>
        </div>
        <div className="row" style={{ alignItems: "flex-start", gap: 16 }}>
          <span className="badge trust" style={{ minWidth: 64, justifyContent: "center" }}>Trust</span>
          <p className="soft" style={{ flex: 1 }}>
            Only evidence Spectract can reproduce earns trust: re-run tests, mutation score, coverage, static analysis. The AI
            never approves its own output.
          </p>
        </div>
      </section>

      <section className="stack-sm">
        <h2>How to try it</h2>
        <ol className="steps soft">
          <li>Open Merge requests and import the demo test set.</li>
          <li>Pick one, for example the loyalty discount with a broken earlier requirement.</li>
          <li>Switch between the Strict, Balanced and Lean profiles and watch the decisions change.</li>
          <li>Record your own decision at the bottom; the time you spent is measured.</li>
        </ol>
      </section>
    </main>
  );
}
