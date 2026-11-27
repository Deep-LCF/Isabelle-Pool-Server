(* IPS_Strict_Queries.ML — the two queries on a step built on IPS_Strict.ML: the door before it
   and the oracle walk after it (in both modes; the door's findings in the strict mode only).
   They are registered here, not in IPS_Strict.ML, since big-step's check theory embeds that file
   (server/app/strict/strict_check.py). They run as IPS_State_Queries.ML describes. *)

(* U16 (SRV-33): the strict door and the oracle walk of a step (IPS_Strict.ML, loaded by the
   wrapper theory before this file). `strict_before` runs on the command before a step (args:
   strict flag, the step's text, the step's token): in the strict mode the door findings of
   the text, refused before anything runs; it keeps the names of the facts the theory holds
   under the token, in the prover (IR-37). `strict_after` runs on the step's last command
   (args: strict flag, the door text, the token).
   Its door text is the step's own commands as PIDE parsed them, or the whole node for a
   document (round 3 review IR-19), so the door, the `unnamed` and `sorry` flags agree with
   what Isabelle ran. It reports the door findings (strict), the flags, the facts the step
   added that rest on an oracle (`oracle` rows) or whose proof, or a proof they use, failed
   (`failed` rows: the walk does not raise, IR-21), and in the permissive mode, for an
   unnamed goal, whether the theory holds a fact resting on `sorry` or on a failed proof
   (O13). One line per item, tab-separated. *)

fun ips_strict_theory st = Proof_Context.theory_of (Toplevel.context_of st);
fun ips_flag args i = (case drop i args of x :: _ => x = "1" | [] => false);
fun ips_arg args i = (case drop i args of x :: _ => x | [] => "");
fun ips_bit b = if b then "1" else "0";

val _ =
  Query_Operation.register {name = "isabelle_pool_server_strict_before", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val thy = ips_strict_theory st;
        val findings =
          if ips_flag args 0
          then IPS_Strict.step_findings (Thy_Header.get_keywords thy)
            (IPS_Strict.text_tokens thy (ips_arg args 1))
          else [];
      in
        List.app (fn f => writeln_result ("finding\t" ^ f)) findings;
        if ips_arg args 2 <> "" then IPS_Strict.remember (ips_arg args 2) thy else ()
      end);

val _ =
  Query_Operation.register {name = "isabelle_pool_server_strict_after", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val thy = ips_strict_theory st;
        val strict = ips_flag args 0;
        val keywords = Thy_Header.get_keywords thy;
        val toks = IPS_Strict.text_tokens thy (ips_arg args 1);
        val findings = if strict then IPS_Strict.step_findings keywords toks else [];
        val unnamed = not (null (IPS_Strict.unnamed_goals keywords toks));
        val rows = IPS_Strict.new_fact_rows thy (IPS_Strict.recall (ips_arg args 2));
        fun row (name, IPS_Strict.Oracles os) = "oracle\t" ^ name ^ "\t" ^ commas os
          | row (name, IPS_Strict.Failed msg) =
              "failed\t" ^ name ^ "\t" ^ translate_string (fn "\t" => " " | c => c) msg;
      in
        List.app (fn f => writeln_result ("finding\t" ^ f)) findings;
        writeln_result ("unnamed\t" ^ ips_bit unnamed);
        writeln_result ("sorry\t" ^ ips_bit (IPS_Strict.has_sorry_command toks));
        List.app (writeln_result o row) rows;
        if not strict andalso unnamed
        then writeln_result ("theory_sorry\t" ^ ips_bit (IPS_Strict.rests_on_sorry thy))
        else ()
      end);
