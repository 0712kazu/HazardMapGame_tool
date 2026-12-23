open(IN,"tmp.csv") || die "Can't open tmp.csv\n";
open(GEN,">p20.gen") || die "Can't open p20.gen\n";
open(CSV,">p20.csv") || die "Can't open p20.csv\n";
$id=0;
while(<IN>){
	s/\s+$//;
	@fld=split(/,/,$_,-1);
	$id++;
	print GEN "$id,$fld[15],$fld[14]\n";
	print CSV "$id,$fld[0],$fld[1],$fld[2],$fld[3],$fld[4],$fld[5],$fld[6],$fld[7],$fld[8],$fld[9],$fld[10],$fld[11],$fld[12],$fld[13]\n";
}
print GEN "end\n";
