(* IPS_Prover_Pid.ML — the OS pid of this ML process, and the protocol command that answers it
   (Scala Heap_Watch). *)

signature IPS_PROVER_PID =
sig
  val ml_pid: unit -> string
end;

structure IPS_Prover_Pid : IPS_PROVER_PID =
struct

(* === The OS pid of THIS ML process, asked once at the prover's start (the protocol command
   below; Scala Heap_Watch.ask_pid): the server maps it to the process's resident size in /proc.
   The heap figures come from Isabelle's own statistics stream (Session.runtime_statistics), not
   from here. The pid is read from /proc/self: PolyML.ml_pid and Posix are hidden from user-level
   ML by the sanitized name space (only Pure's bootstrap sees them), while readLink on /proc/self
   is not. Where /proc is absent (a non-Linux host) the answer is "". === *)

fun ml_pid () =
  let
    fun proc_stat_pid () =
      hd (String.tokens Char.isSpace (File.read (Path.explode "/proc/self/stat")));
  in
    (case try OS.FileSys.readLink "/proc/self" of
      SOME pid => pid
    | NONE => the_default "" (try proc_stat_pid ()))
  end;

end;

(* The prover's pid, asked once at its start (Scala Heap_Watch.Pid_Handler): a protocol command,
   answered with a protocol message of IPS's own function name, as Isabelle's print_operations
   command is (src/Pure/Tools/print_operation.ML). *)
val _ =
  Protocol_Command.define "isabelle_pool_server.ml_pid"
    (fn _ => Output.protocol_message
      [Markup.function "isabelle_pool_server_ml_pid", ("pid", IPS_Prover_Pid.ml_pid ())] []);
