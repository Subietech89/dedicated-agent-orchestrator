import argparse


def main() -> None:
    parser = argparse.ArgumentParser(description="{{project_name}}")
    parser.add_argument("--name", default="world")
    args = parser.parse_args()
    print(f"Hello, {args.name}! ({{project_slug}})")


if __name__ == "__main__":
    main()
