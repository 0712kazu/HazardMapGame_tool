open(IN1,"gyosei.csv") || die "Can' open gyosei.csv\n";
open(IN2,"mesh_all.csv") || die "Can't open mesh_all.csv\n";
$hed=<IN2>;
while(<IN2>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$ck{$fld[0]}=1;
}
while(<IN1>){
	s/\s+$//;
	@fld=split(/,/,$_);
	if($ck{$fld[0]} ne '1'){
		print("$_\n");
	}
}
close(IN1);
close(IN2);
