# Machine Learning, Frame by Frame

By Chelsea Troy

Statistical learning and machine learning, one frame at a time. Every chapter pairs Jupyter notebooks, which you
can run and edit right in your browser, with walkthroughs that step through how each model learns.

**Read it:** https://chelseatroy.github.io/machine-learning-frame-by-frame/

The book covers probability and distributions, data tools and common statistical errors, classical models
(k-nearest neighbors, linear and logistic regression, GAMs), resampling and model selection, neural networks,
ensembles, clustering, recommender systems, and time series.

## Using it in a course

The book doesn't depend on any one course. Link your students to a chapter, or to a single notebook or
walkthrough page; each one has its own URL.

## How it's built

| Path | What it is |
|---|---|
| `book.yml` | The chapters: what's in each one, in what order, the connecting text, and the "Predict, then check" cards |
| `chapters/NN-name/` | Each chapter's notebooks, and the data files they read |
| `walkthroughs/` | The step-by-step walkthroughs (standalone HTML pages) |
| `tools/build_book.py` | Turns all of the above into pages under `docs/` |
| `docs/` | The site's layout, styles, and in-browser Python (Pyodide) |

Every push to `main` rebuilds and republishes the site through `.github/workflows/pages.yml`.

### Preview locally

```sh
tools/serve.sh
```

That serves the book at http://localhost:4000/machine-learning-frame-by-frame/. It needs Ruby 3.3
(`brew install ruby@3.3`) and Python 3; the first run installs everything else inside the repo.

To check `book.yml` without building, run `python3 tools/build_book.py --check`.

## License

All of this book, and any code it references, carries a creative commons ShareAlike license (CC by-SA).

There are basically four terms you can mix and match in a license:

- Attribution (credit the creator—almost all licenses automatically carry this term)
- ShareAlike (anything using this must carry the same license as this does)
- NonCommercial (don’t sell anything using this)
- NoDerivs (don’t adapt, modify, or remix this)

You can quote my stuff and then sell it (multiple people do it), but when you do, please credit me, and your work automatically can also be remixed and sold.

One exception: some walkthroughs use datasets that other people made, like MovieLens (in the Getflix walkthroughs) and the CMU Movie Summary Corpus (in the content-based filtering walkthroughs). My license doesn’t cover those datasets. They keep their own terms, so check those before you reuse the data itself.

The exact version is CC BY-SA 4.0. The full legal text is in [LICENSE](LICENSE).
