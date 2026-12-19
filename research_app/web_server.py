"""Start Streamlit with a warmup for the shared Lakebase connection pool."""
import sys

from research_app.investigation_tasks import warm_lakebase_pool


def main():
    warm_lakebase_pool()

    # Run Streamlit in this process so its queries can use the warmed pool.
    from streamlit.web.cli import main as streamlit_main

    streamlit_main(args=['run', 'app.py', *sys.argv[1:]])


if __name__ == '__main__':
    main()
