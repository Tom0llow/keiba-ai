"""Assemble, register and start the keiba-ai command-line interface."""

import typer

from cli.asof_datamart import datamart_build_asof
from cli.betting_backtest import model_backtest_betting, model_fit_betting_estimator
from cli.combination_odds import (
    model_evaluate_combination_odds,
    model_predict_combination_odds_yearly,
)
from cli.experiment_tracking import model_track_report
from cli.final_odds_evaluation import model_evaluate_final_odds
from cli.jra_van_retriever import main
from cli.make_datamart import datamart_build
from cli.make_features import model_calculate_features, model_explanatory_variables
from cli.model_projection import model_prepare_input
from cli.models import model_audit, model_features, model_predict, model_train, model_walk_forward
from cli.pl_comparison import model_compare_pl_variants
from cli.pl_evaluation import model_evaluate_pl
from cli.pl_prediction import model_predict_pl_live, model_propose_bets_live
from cli.pl_training import model_train_pl
from cli.preprocessor import preprocess_rebuild
from cli.purchase_ledger import model_record_purchases
from cli.purchasing import (
    purchase_check_credentials,
    purchase_disable,
    purchase_enable,
    purchase_register_credentials,
    purchase_resolve,
    purchase_resume,
    purchase_run,
    purchase_stop,
)
from cli.race_day import race_day_report_profit, race_day_run, race_day_test_notification
from cli.real_market import model_prepare_real_input
from cli.reference_datamart import (
    datamart_build_reference,
    datamart_build_reference_prediction,
    datamart_build_reference_prediction_live,
)
from cli.reference_input import model_prepare_reference_input
from cli.stage_models import model_evaluate_stages, model_predict_stages_yearly


def register_feature_commands(model_app: typer.Typer) -> None:
    """Register the audit, features, and explanatory-variables commands."""
    model_app.command("audit")(model_audit)
    model_app.command("features")(model_features)
    model_app.command("explanatory-variables")(model_explanatory_variables)
    model_app.command("calculate-features")(model_calculate_features)


app = typer.Typer(no_args_is_help=True)
preprocess_app = typer.Typer(no_args_is_help=True, help="Publish processed Parquet data.")
model_app = typer.Typer(no_args_is_help=True, help="Build features and evaluate ranking models.")
datamart_app = typer.Typer(
    no_args_is_help=True,
    help="Build a datamart from feature Parquet tables or a fixed processed snapshot.",
)
race_day_app = typer.Typer(no_args_is_help=True, help="Capture race-day odds automatically.")
purchase_app = typer.Typer(no_args_is_help=True, help="Buy decided bets on the voting site.")
app.add_typer(preprocess_app, name="preprocess")
app.add_typer(model_app, name="model")
app.add_typer(datamart_app, name="datamart")
app.add_typer(race_day_app, name="race-day")
app.add_typer(purchase_app, name="purchase")
app.callback(invoke_without_command=True)(main)
preprocess_app.command("rebuild")(preprocess_rebuild)
model_app.command("walk-forward")(model_walk_forward)
register_feature_commands(model_app)
model_app.command("train")(model_train)
model_app.command("predict")(model_predict)
model_app.command("prepare-input")(model_prepare_input)
model_app.command("prepare-real-input")(model_prepare_real_input)
model_app.command("prepare-reference-input")(model_prepare_reference_input)
model_app.command("evaluate-pl")(model_evaluate_pl)
model_app.command("train-pl")(model_train_pl)
model_app.command("predict-pl-live")(model_predict_pl_live)
model_app.command("propose-bets-live")(model_propose_bets_live)
model_app.command("evaluate-final-odds")(model_evaluate_final_odds)
model_app.command("backtest-betting")(model_backtest_betting)
model_app.command("fit-betting-estimator")(model_fit_betting_estimator)
model_app.command("record-purchases")(model_record_purchases)
model_app.command("track-report")(model_track_report)
model_app.command("compare-pl-variants")(model_compare_pl_variants)
model_app.command("predict-stages-yearly")(model_predict_stages_yearly)
model_app.command("evaluate-stages")(model_evaluate_stages)
model_app.command("predict-combination-odds-yearly")(model_predict_combination_odds_yearly)
model_app.command("evaluate-combination-odds")(model_evaluate_combination_odds)
datamart_app.command("build")(datamart_build)
datamart_app.command("build-reference")(datamart_build_reference)
datamart_app.command("build-reference-prediction")(datamart_build_reference_prediction)
datamart_app.command("build-reference-prediction-live")(datamart_build_reference_prediction_live)
datamart_app.command("build-asof")(datamart_build_asof)
race_day_app.command("run")(race_day_run)
race_day_app.command("test-notification")(race_day_test_notification)
race_day_app.command("report-profit")(race_day_report_profit)
purchase_app.command("register-credentials")(purchase_register_credentials)
purchase_app.command("check-credentials")(purchase_check_credentials)
purchase_app.command("run")(purchase_run)
purchase_app.command("resolve")(purchase_resolve)
purchase_app.command("enable")(purchase_enable)
purchase_app.command("disable")(purchase_disable)
purchase_app.command("stop")(purchase_stop)
purchase_app.command("resume")(purchase_resume)

if __name__ == "__main__":
    app()
